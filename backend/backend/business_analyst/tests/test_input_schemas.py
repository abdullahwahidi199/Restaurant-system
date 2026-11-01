"""Lossless whole-schema sharing and real request/execution compatibility."""
import copy
import json
import time
from dataclasses import replace
from types import SimpleNamespace

from django.test import SimpleTestCase
from jsonschema import Draft202012Validator

from ai_assistant.testing import ScriptedProvider
from business_analyst.config import Limits
from business_analyst.context import principal_for
from business_analyst.documents import DocumentRepository
from business_analyst.errors import OperationError
from business_analyst.executor import BatchExecutor
from business_analyst.input_schemas import compact_input_schemas
from business_analyst.models import TurnAudit
from business_analyst.registry import json_bytes, production_registry
from business_analyst.service import ConversationService
from business_analyst.tools import definitions
from .helpers import DatabaseFixture, batch, final, invocation
from .schema_helpers import expand_input_schemas


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


CASES = [
    ("list_orders", {"order_type": "delivery", "status": "completed", "date_from": "2026-10-01",
                     "date_to": "2026-10-31", "page_size": 2, "sort": "order_number"},
     [{"page_size": 51}, {"status": "Completed"}, {"date_from": "yesterday"}]),
    ("get_inventory_summary", {"unit": "kg", "stock_status": "low_stock", "is_active": True},
     [{"unit": "boxes"}, {"ingredient_id": 0}, {"is_active": "true"}]),
    ("get_payroll_records_summary", {"date_from": "2026-10-01", "date_to": "2026-10-31",
                                    "payroll_status": "approved", "date_basis": "period_overlap", "page_size": 2},
     [{"payroll_status": "Approved"}, {"date_basis": "payment"}, {"page_size": 51}]),
    ("get_contractor_summary", {"date_from": "2026-01-01", "date_to": "2026-01-31", "is_active": True},
     [{"date_from": "01/01/2026"}, {"contractor_id": 0}, {"search": ""}]),
    ("get_expense_summary", {"currency": "USD", "date_from": "2026-01-01", "date_to": "2026-01-31"},
     [{"currency": "EUR"}, {"date_to": "today"}, {"name": "x" * 201}]),
]


class SharedInputSchemaTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.documents = DocumentRepository()
        cls.registry = production_registry(cls.documents)
        cls.original = cls.documents.capability_map(SimpleNamespace(role="Admin"), cls.registry)
        cls.compact = compact_input_schemas(cls.original)

    def test_every_registered_schema_expands_exactly_with_no_missing_metadata(self):
        restored = expand_input_schemas(self.compact)
        self.assertEqual(canonical(restored), canonical(self.original))
        tools = [t for d in restored["domains"] for t in d["tools"]]
        self.assertEqual({t["id"] for t in tools}, {t.id for t in definitions()})
        self.assertEqual(len(tools), len({t["id"] for t in tools}))
        for tool in tools:
            with self.subTest(tool=tool["id"]):
                original = self.registry.get(tool["id"])
                self.assertEqual(canonical(tool["parameters"]), canonical(original.parameters))
                self.assertEqual(tool["knowledge_ids"], list(original.knowledge_ids))
                self.assertEqual(tool["description"], original.description)
                Draft202012Validator.check_schema(tool["parameters"])
        self.assertEqual(sum(len(d["documents"]) for d in restored["domains"]), 78)

    def test_references_have_no_collisions_or_unresolved_or_unused_definitions(self):
        originals = {t["id"]: t for d in self.original["domains"] for t in d["tools"]}
        identities = {}
        for domain in self.compact["domains"]:
            for tool in domain["tools"]:
                self.assertEqual(set(tool["parameters"]), {"$ref"})
                identity = tool["parameters"]["$ref"].removeprefix("#/$defs/")
                self.assertIn(identity, self.compact["$defs"])
                schema = canonical(originals[tool["id"]]["parameters"])
                self.assertEqual(identities.setdefault(identity, schema), schema)
                self.assertEqual(canonical(self.compact["$defs"][identity]), schema)
        self.assertEqual(set(identities), set(self.compact["$defs"]))
        self.assertEqual(len(set(identities.values())), len(identities))
        self.assertEqual(list(self.compact["$defs"]), [f"p{i}" for i in range(1, len(identities) + 1)])
        self.assertLess(len(json_bytes(self.compact)), len(json_bytes(self.original)))

    def test_determinism_original_order_and_copy_isolation(self):
        fresh = DocumentRepository()
        second = compact_input_schemas(fresh.capability_map(SimpleNamespace(role="Admin"), production_registry(fresh)))
        self.assertEqual(json_bytes(second), json_bytes(self.compact))
        changed = copy.deepcopy(self.compact)
        changed["$defs"]["p1"]["properties"].clear()
        changed["domains"][0]["documents"].clear()
        self.assertEqual(json_bytes(compact_input_schemas(self.original)), json_bytes(self.compact))
        for domain in self.original["domains"]:
            for tool in domain["tools"]:
                self.assertEqual(tool["parameters"], self.registry.get(tool["id"]).parameters)
        with self.assertRaises(ValueError):
            compact_input_schemas(self.compact)

    def test_only_object_order_is_normalized_all_constraints_remain_distinct(self):
        rich = {"type": "object", "additionalProperties": False, "required": ["name", "items"],
            "properties": {
                "name": {"type": "string", "minLength": 2, "maxLength": 8, "pattern": "^[A-Z]+$", "enum": ["AB", "CD"], "default": "AB"},
                "amount": {"type": "number", "minimum": 0, "maximum": 10, "exclusiveMinimum": -1,
                           "exclusiveMaximum": 11, "multipleOf": 0.5, "default": 1.0},
                "items": {"type": "array", "minItems": 1, "maxItems": 2, "uniqueItems": True,
                          "items": {"type": "object", "additionalProperties": False, "required": ["id"],
                                    "properties": {"id": {"type": "integer", "minimum": 1}}}},
                "flag": {"type": "boolean", "default": False}},
            "dependentRequired": {"amount": ["flag"]}, "x-annotation": "preserve unknown annotations"}
        reordered = copy.deepcopy(rich)
        reordered["properties"] = dict(reversed(list(reordered["properties"].items())))
        nested = reordered["properties"]["items"]["items"]
        reordered["properties"]["items"]["items"] = dict(reversed(list(nested.items())))
        schemas = [rich, dict(reversed(list(reordered.items())))]
        variations = [
            (("required",), ["name"]), (("additionalProperties",), True),
            (("properties", "name", "type"), "integer"), (("properties", "name", "minLength"), 1),
            (("properties", "name", "maxLength"), 9), (("properties", "name", "pattern"), "^[A-Z]*$"),
            (("properties", "name", "enum"), ["AB"]), (("properties", "name", "default"), "CD"),
            (("properties", "amount", "minimum"), 1), (("properties", "amount", "maximum"), 9),
            (("properties", "amount", "exclusiveMinimum"), 0), (("properties", "amount", "exclusiveMaximum"), 10),
            (("properties", "amount", "multipleOf"), 1), (("properties", "amount", "default"), 1),
            (("properties", "items", "minItems"), 0), (("properties", "items", "maxItems"), 3),
            (("properties", "items", "uniqueItems"), False),
            (("properties", "items", "items", "required"), []),
            (("properties", "items", "items", "additionalProperties"), True),
            (("properties", "items", "items", "properties", "id", "minimum"), 2),
            (("properties", "flag", "default"), 0), (("dependentRequired",), {}),
            (("x-annotation",), "different annotation"), (("required",), ["items", "name"]),
        ]
        for path, value in variations:
            schema = copy.deepcopy(rich)
            node = schema
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            schemas.append(schema)
        catalog = {"domains": [{"documents": [], "tools": [{"id": f"t{i}", "parameters": s} for i, s in enumerate(schemas)]}]}
        compact = compact_input_schemas(catalog)
        self.assertEqual(len(compact["$defs"]), len(schemas) - 1)
        self.assertEqual(canonical(expand_input_schemas(compact)), canonical(catalog))
        refs = [t["parameters"]["$ref"] for t in compact["domains"][0]["tools"]]
        self.assertEqual(refs[0], refs[1])
        self.assertEqual(len(set(refs[2:])), len(variations))

    def test_five_domains_validate_values_required_fields_defaults_and_limits_identically(self):
        expanded = expand_input_schemas(self.compact)
        entries = {t["id"]: t for d in expanded["domains"] for t in d["tools"]}
        for identity, valid, invalids in CASES:
            original = self.registry.get(identity)
            reconstructed = replace(original, parameters=entries[identity]["parameters"])
            with self.subTest(tool=identity):
                expected = self.registry.validate_parameters(original, valid)
                self.assertEqual(self.registry.validate_parameters(reconstructed, valid), expected)
                if "page" in original.parameters["properties"]:
                    self.assertEqual(expected["page"], 1)
                for invalid in [*invalids, {"restaurant_id": 1}]:
                    for tool in (original, reconstructed):
                        with self.assertRaises(OperationError) as caught:
                            self.registry.validate_parameters(tool, invalid)
                        self.assertEqual(caught.exception.code, "INVALID_PARAMETERS")
        for identity, entry in entries.items():
            if entry["parameters"].get("required"):
                self.assertFalse(Draft202012Validator(entry["parameters"]).is_valid({}), identity)


class SharedSchemaExecutionTests(DatabaseFixture):
    def test_five_domains_select_from_references_and_execute_one_batch_in_two_calls(self):
        registry = production_registry(self.documents)
        def select(request):
            supplied = json.loads(request["messages"][1]["content"].split("\n", 1)[1])
            expanded = expand_input_schemas(supplied)
            self.assertEqual(expanded, self.documents.capability_map(principal_for(self.admin), registry))
            entries = {t["id"]: t for d in expanded["domains"] for t in d["tools"]}
            tools = []
            docs = []
            for index, (identity, parameters, _) in enumerate(CASES):
                Draft202012Validator(entries[identity]["parameters"]).validate(parameters)
                tools.append(invocation(identity, f"domain_{index}", **parameters))
                docs.append(entries[identity]["knowledge_ids"][0])
            return batch(list(dict.fromkeys(docs)), tools)
        def answer(request):
            result = json.loads(request["messages"][-1]["content"])
            self.assertTrue(all(r["ok"] for r in result["results"]), result)
            self.assertEqual(sum(r["kind"] == "tool" for r in result["results"]), 5)
            return final("Each result describes the requested authorized population.", citations=[r["evidence_id"] for r in result["results"]])
        provider = ScriptedProvider([select, answer])
        response = ConversationService(provider=provider, registry=registry).reply(user=self.admin, question="Compare the five requested populations.")
        turn = TurnAudit.objects.get(pk=response["request_id"])
        self.assertEqual((turn.model_calls, turn.batches, turn.status), (2, 1, "completed"))

    def test_modified_presentational_definitions_cannot_relax_backend_validation(self):
        registry = production_registry(self.documents)
        catalog = compact_input_schemas(self.documents.capability_map(principal_for(self.admin), registry))
        tool = next(t for d in catalog["domains"] for t in d["tools"] if t["id"] == "list_orders")
        identity = tool["parameters"]["$ref"].split("/")[-1]
        catalog["$defs"][identity]["properties"]["page_size"]["maximum"] = 99999
        self.assertTrue(Draft202012Validator(catalog["$defs"][identity]).is_valid({"page_size": 9999}))
        with self.assertRaises(OperationError):
            registry.validate_parameters(registry.get("list_orders"), {"page_size": 9999})
        self.assertEqual(registry.get("list_orders").parameters["properties"]["page_size"]["maximum"], 50)
        result = BatchExecutor(self.documents, registry, Limits()).execute(
            {"document_ids": [], "tools": [invocation("list_orders", "untrusted", page_size=9999)]},
            user=self.admin, binding=principal_for(self.admin).binding, deadline=time.monotonic() + 30)
        self.assertEqual(result["results"][0]["error"]["code"], "INVALID_PARAMETERS")
        self.assertNotIn("data", result["results"][0])
