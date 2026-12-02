import { useState } from "react";
import { ShoppingBag, Truck } from "lucide-react";
import { useTranslation } from "react-i18next";
import DeliveryOrderForm from "../Cashier/components/DeliveryOrderForm";
import TakeAwayForm from "../Cashier/components/TakeAwayOrderForm";

const orderTypes = [
  { value: "delivery", labelKey: "legacy.delivery_order_4081c2f7", icon: Truck },
  { value: "takeaway", labelKey: "legacy.takeaway_order_32e0d890", icon: ShoppingBag },
];

export default function CallOperatorOrders() {
  const { t, i18n } = useTranslation();
  const [orderType, setOrderType] = useState("delivery");

  return (
    <div dir={i18n.dir()}>
      <div className="border-b border-gray-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-3 px-4 py-3 sm:px-6 lg:px-8">
          <span className="text-sm font-semibold text-gray-700">
            {t("legacy.call_operator_6845a9a1")}
          </span>
          <div
            role="group"
            aria-label={t("modal.order_type")}
            className="flex flex-wrap gap-2"
          >
            {orderTypes.map(({ value, labelKey, icon: Icon }) => (
              <button
                key={value}
                type="button"
                aria-pressed={orderType === value}
                onClick={() => setOrderType(value)}
                className={`flex items-center gap-2 rounded-xl border px-4 py-2 text-sm font-medium transition-colors ${
                  orderType === value
                    ? "border-emerald-600 bg-emerald-600 text-white"
                    : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50"
                }`}
              >
                <Icon size={16} aria-hidden="true" />
                {t(labelKey)}
              </button>
            ))}
          </div>
        </div>
      </div>
      {orderType === "delivery" ? <DeliveryOrderForm /> : <TakeAwayForm />}
    </div>
  );
}
