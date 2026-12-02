import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  DollarSign,
  ImagePlus,
  Languages,
  Layers3,
  Loader2,
  Plus,
  Trash2,
  Upload,
  Utensils,
  X,
} from "lucide-react";
import Select from "react-select";

import instance from "../../../api/axiosInstance";
import { getApiErrorMessage } from "../../../utils/apiError";
import { useTranslation as useAutoTranslation } from "react-i18next";

const inputClass = "theme-input h-11 w-full px-3 text-sm";
const textAreaClass = "theme-textarea min-h-24 w-full px-3 py-2.5 text-sm";

const themeVar = (name) =>
  getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const selectStyles = {
  control: (base, state) => ({
    ...base,
    minHeight: 42,
    borderRadius: 8,
    backgroundColor: themeVar("--theme-input-bg"),
    borderColor: state.isFocused
      ? themeVar("--theme-input-focus")
      : themeVar("--theme-input-border"),
    boxShadow: state.isFocused
      ? `0 0 0 4px ${themeVar("--theme-input-ring")}`
      : "none",
    color: themeVar("--theme-text-primary"),
    ":hover": { borderColor: themeVar("--theme-border-strong") },
  }),
  singleValue: (base) => ({ ...base, color: themeVar("--theme-text-primary") }),
  input: (base) => ({ ...base, color: themeVar("--theme-text-primary") }),
  menuPortal: (base) => ({ ...base, zIndex: 60 }),
  menu: (base) => ({
    ...base,
    zIndex: 60,
    backgroundColor: themeVar("--theme-surface"),
  }),
};

function Field({ label, hint, children }) {
  return (
    <label className="block">
      <span className="text-sm font-medium theme-text-secondary">{label}</span>
      <span className="mt-2 block">{children}</span>
      {hint && (
        <span className="mt-1 block text-xs theme-text-muted">{hint}</span>
      )}
    </label>
  );
}

function Section({ icon: Icon, title, description, children }) {
  return (
    <section className="rounded-lg border border-gray-200 bg-white p-4">
      <div className="mb-4 flex items-start gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-gray-100 text-gray-700">
          <Icon className="h-4 w-4" />
        </span>
        <div>
          <h3 className="text-sm font-semibold text-gray-950">{title}</h3>
          <p className="mt-1 text-xs leading-5 text-gray-500">{description}</p>
        </div>
      </div>
      {children}
    </section>
  );
}

export default function PlatterAddModal({
  onClose,
  onItemAdded,
  selectedcategoryid,
}) {
                 const { t: autoT } = useAutoTranslation();
  const [menuItems, setMenuItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [imagePreview, setImagePreview] = useState("");

  const [formData, setFormData] = useState({
    name: "",
    name_dari: "",
    name_pashto: "",
    description: "",
    description_dari: "",
    description_pashto: "",
    price: "",
    image: null,
    items: [{ menu_item: "", quantity: 1 }],
  });

  useEffect(() => {
    const fetchMenuItems = async () => {
      try {
        const res = await instance.get("/menu/menu-items/");
        setMenuItems(res.data);
      } catch (err) {
        console.error("Failed to load menu items:", err);
      }
    };

    fetchMenuItems();
  }, []);

  useEffect(() => {
    return () => {
      if (imagePreview) URL.revokeObjectURL(imagePreview);
    };
  }, [imagePreview]);

  const menuOptions = useMemo(
    () =>
      menuItems.map((item) => ({
        value: item.id,
        label: `${item.name} - AFN ${item.price}`,
      })),
    [menuItems],
  );

  const validItems = formData.items.filter(
    (item) => item.menu_item && Number(item.quantity) > 0,
  );

  const handleChange = (event) => {
    setFormData((prev) => ({
      ...prev,
      [event.target.name]: event.target.value,
    }));
  };

  const handleImageChange = (event) => {
    const file = event.target.files?.[0];
    if (!file) return;

    if (imagePreview) URL.revokeObjectURL(imagePreview);
    setFormData((prev) => ({ ...prev, image: file }));
    setImagePreview(URL.createObjectURL(file));
  };

  const removeImage = () => {
    if (imagePreview) URL.revokeObjectURL(imagePreview);
    setFormData((prev) => ({ ...prev, image: null }));
    setImagePreview("");
  };

  const addPlatterItem = () => {
    setFormData((prev) => ({
      ...prev,
      items: [...prev.items, { menu_item: "", quantity: 1 }],
    }));
  };

  const updatePlatterItem = (index, field, value) => {
    setFormData((prev) => ({
      ...prev,
      items: prev.items.map((item, rowIndex) =>
        rowIndex === index ? { ...item, [field]: value } : item,
      ),
    }));
  };

  const removePlatterItem = (index) => {
    setFormData((prev) => ({
      ...prev,
      items: prev.items.filter((_, rowIndex) => rowIndex !== index),
    }));
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (loading) return;

    setError("");
    if (!selectedcategoryid) {
      setError(
        autoT("platter_form.category_required", {
          defaultValue: "Select a menu category before creating a platter.",
        }),
      );
      return;
    }
    if (validItems.length === 0) {
      setError(autoT("legacy.please_select_at_least_one_item_cc00fadd"));
      return;
    }

    setLoading(true);

    try {
      const payload = new FormData();
      payload.append("name", formData.name);
      payload.append("name_dari", formData.name_dari);
      payload.append("name_pashto", formData.name_pashto);
      payload.append("description", formData.description);
      payload.append("description_dari", formData.description_dari);
      payload.append("description_pashto", formData.description_pashto);
      payload.append("price", formData.price);
      payload.append("category", selectedcategoryid);
      payload.append("is_manually_available", "true");
      payload.append(
        "items",
        JSON.stringify(
          validItems.map((item) => ({
            menu_item: Number(item.menu_item),
            quantity: Number(item.quantity),
          })),
        ),
      );

      if (formData.image) payload.append("image", formData.image);

      await instance.post("/menu/platters/", payload, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      onItemAdded();
      onClose();
    } catch (err) {
      setError(
        getApiErrorMessage(
          err,
          autoT("platter_form.create_failed", {
            defaultValue: "Could not create the platter. Please try again.",
          }),
        ),
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-gray-950/50 p-4 backdrop-blur-sm"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <motion.div
        initial={{ y: 18, opacity: 0, scale: 0.98 }}
        animate={{ y: 0, opacity: 1, scale: 1 }}
        exit={{ y: 18, opacity: 0, scale: 0.98 }}
        transition={{ duration: 0.18 }}
        className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-lg bg-gray-50 shadow-2xl"
      >
        <div className="flex items-start justify-between gap-4 border-b border-gray-200 bg-white px-5 py-4">
          <div>
            <p className="text-xs font-semibold uppercase text-gray-500">
              {autoT("labels.platter")}
            </p>
            <h2 className="mt-1 text-xl font-semibold text-gray-950">
              {autoT("legacy.add_new_platter_4b6ca553")}
            </h2>
            <p className="mt-1 text-sm text-gray-500">
              {autoT("legacy.bundle_multiple_menu_items_with_a_single_price_and_ava_3d8e3267")}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="inline-flex h-10 w-10 items-center justify-center rounded-lg border border-gray-200 bg-white text-gray-500 transition hover:bg-gray-50 hover:text-gray-950 focus:outline-none focus:ring-2 focus:ring-gray-950"
            aria-label={autoT("legacy.close_platter_modal_8d99df3a")}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="overflow-y-auto p-5">
          <div className="grid gap-4 lg:grid-cols-[1.05fr_0.95fr]">
            <div className="space-y-4">
              <Section
                icon={Layers3}
                title={autoT("settings_center.nav.general")}
                description={autoT("legacy.name_and_describe_the_platter_for_staff_and_customer_f_a85ea7ce")}
              >
                <div className="space-y-4">
                  <Field label={autoT("legacy.platter_name_1619bed9")}>
                    <input
                      name="name"
                      placeholder={autoT("legacy.e_g_family_feast_3178f4cc")}
                      className={inputClass}
                      value={formData.name}
                      onChange={handleChange}
                      required
                    />
                  </Field>
                  <Field label={autoT("description")}>
                    <textarea
                      name="description"
                      placeholder={autoT("legacy.short_description_of_the_platter_0b31a02c")}
                      rows={3}
                      className={textAreaClass}
                      value={formData.description}
                      onChange={handleChange}
                    />
                  </Field>
                </div>
              </Section>

              <Section
                icon={Languages}
                title={autoT("legacy.translations_8ad8302d")}
                description={autoT("legacy.optional_localized_names_and_descriptions_for_multilin_dbedfa9e")}
              >
                <div className="grid gap-4 md:grid-cols-2">
                  <Field label={autoT("legacy.dari_name_39072a2e")}>
                    <input
                      name="name_dari"
                      placeholder={autoT("legacy.platter_name_in_dari_f84868f5")}
                      dir="rtl"
                      className={inputClass}
                      value={formData.name_dari}
                      onChange={handleChange}
                    />
                  </Field>
                  <Field label={autoT("legacy.pashto_name_fcbb52c5")}>
                    <input
                      name="name_pashto"
                      placeholder={autoT("legacy.platter_name_in_pashto_339d4f09")}
                      dir="rtl"
                      className={inputClass}
                      value={formData.name_pashto}
                      onChange={handleChange}
                    />
                  </Field>
                  <Field label={autoT("legacy.dari_description_f2d9dcc8")}>
                    <textarea
                      name="description_dari"
                      placeholder={autoT("legacy.description_in_dari_ee53e8af")}
                      dir="rtl"
                      rows={3}
                      className={textAreaClass}
                      value={formData.description_dari}
                      onChange={handleChange}
                    />
                  </Field>
                  <Field label={autoT("legacy.pashto_description_4c13a593")}>
                    <textarea
                      name="description_pashto"
                      placeholder={autoT("legacy.description_in_pashto_e7e4e941")}
                      dir="rtl"
                      rows={3}
                      className={textAreaClass}
                      value={formData.description_pashto}
                      onChange={handleChange}
                    />
                  </Field>
                </div>
              </Section>

              <Section
                icon={Utensils}
                title={autoT("legacy.platter_items_c8f004b0")}
                description={autoT("legacy.choose_the_menu_items_included_in_this_platter_and_the_6e7ed465")}
              >
                <div className="space-y-3">
                  {formData.items.map((item, index) => (
                    <div
                      key={index}
                      className="grid gap-3 rounded-lg border border-gray-200 bg-gray-50 p-3 md:grid-cols-[1fr_110px_40px]"
                    >
                      <div>
                        <span className="mb-2 block text-xs font-medium text-gray-500">
                          {autoT("legacy.menu_item_f23d4cbe")}
                        </span>
                        <Select
                          options={menuOptions}
                          value={menuOptions.find(
                            (option) => option.value === item.menu_item,
                          )}
                          onChange={(selected) =>
                            updatePlatterItem(
                              index,
                              "menu_item",
                              selected?.value || "",
                            )
                          }
                          placeholder={autoT("legacy.select_an_item_10dbf591")}
                          styles={selectStyles}
                          menuPortalTarget={document.body}
                          menuPosition="fixed"
                        />
                      </div>

                      <label>
                        <span className="mb-2 block text-xs font-medium text-gray-500">
                          {autoT("inventory_manager.common.quantity")}
                        </span>
                        <input
                          type="number"
                          min="0.01"
                          step="any"
                          className={inputClass}
                          value={item.quantity}
                          onChange={(event) =>
                            updatePlatterItem(
                              index,
                              "quantity",
                              event.target.value,
                            )
                          }
                        />
                      </label>

                      <button
                        type="button"
                        onClick={() => removePlatterItem(index)}
                        className="mt-6 inline-flex h-10 w-10 items-center justify-center rounded-lg border border-gray-200 bg-white text-gray-500 transition hover:border-rose-200 hover:bg-rose-50 hover:text-rose-600 focus:outline-none focus:ring-2 focus:ring-rose-500"
                        aria-label={autoT("legacy.remove_platter_item_d3e135f7")}
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  ))}

                  <button
                    type="button"
                    onClick={addPlatterItem}
                    className="inline-flex items-center gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm font-semibold text-gray-700 transition hover:bg-gray-50 hover:text-gray-950"
                  >
                    <Plus className="h-4 w-4" />
                    {autoT("legacy.add_menu_item_2ca3f4f4")}
                  </button>
                </div>
              </Section>
            </div>

            <div className="space-y-4">
              <Section
                icon={ImagePlus}
                title={autoT("legacy.image_50e19fda")}
                description={autoT("legacy.use_a_clear_image_that_represents_the_complete_platter_2bcd1225")}
              >
                <div className="overflow-hidden rounded-lg border border-dashed border-gray-300 bg-gray-50">
                  {imagePreview ? (
                    <div className="relative">
                      <img
                        src={imagePreview}
                        alt={autoT("legacy.platter_preview_00d824c5")}
                        className="aspect-[4/3] w-full object-cover"
                      />
                      <button
                        type="button"
                        onClick={removeImage}
                        className="absolute right-3 top-3 inline-flex h-9 w-9 items-center justify-center rounded-lg bg-white/90 text-gray-700 shadow-sm transition hover:bg-white hover:text-rose-600"
                        aria-label={autoT("legacy.remove_selected_image_5e01adf1")}
                      >
                        <X className="h-4 w-4" />
                      </button>
                    </div>
                  ) : (
                    <label className="flex aspect-[4/3] cursor-pointer flex-col items-center justify-center px-6 text-center transition hover:bg-white">
                      <Upload className="h-8 w-8 text-gray-400" />
                      <span className="mt-3 text-sm font-semibold text-gray-700">
                        {autoT("legacy.upload_platter_image_8c725e67")}
                      </span>
                      <span className="mt-1 text-xs text-gray-500">
                        {autoT("legacy.png_or_jpg_ideally_4_3_8c286aad")}
                      </span>
                      <input
                        type="file"
                        accept="image/*"
                        onChange={handleImageChange}
                        className="sr-only"
                      />
                    </label>
                  )}
                </div>
                {imagePreview && (
                  <label className="mt-3 inline-flex cursor-pointer items-center gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm font-semibold text-gray-700 transition hover:bg-gray-50">
                    <Upload className="h-4 w-4" />
                    {autoT("legacy.replace_image_bc0a102a")}
                    <input
                      type="file"
                      accept="image/*"
                      onChange={handleImageChange}
                      className="sr-only"
                    />
                  </label>
                )}
              </Section>

              <Section
                icon={DollarSign}
                title={autoT("landing.marketplace.footer.links.pricing")}
                description={autoT("legacy.set_the_selling_price_customers_and_staff_will_see_502ba60b")}
              >
                <Field label={autoT("menuDetails.price")}>
                  <div className="relative">
                    <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm font-semibold text-gray-400">
                      {autoT("labels.afn")}
                    </span>
                    <input
                      name="price"
                      type="number"
                      min="0"
                      step="0.01"
                      placeholder="0.00"
                      className={`${inputClass} pl-14`}
                      value={formData.price}
                      onChange={handleChange}
                      required
                    />
                  </div>
                </Field>
              </Section>
            </div>
          </div>

          <div className="sticky bottom-0 -mx-5 mt-5 flex flex-col gap-3 border-t border-gray-200 bg-white/95 px-5 py-4 backdrop-blur sm:flex-row sm:items-center sm:justify-end">
            {error && (
              <p role="alert" className="text-sm text-rose-600 sm:me-auto sm:flex-1">
                {error}
              </p>
            )}
            <button
              type="button"
              onClick={onClose}
              className="inline-flex h-11 items-center justify-center rounded-lg border border-gray-200 bg-white px-4 text-sm font-semibold text-gray-700 transition hover:bg-gray-50 hover:text-gray-950 focus:outline-none focus:ring-2 focus:ring-gray-950"
            >
              {autoT("staff.cancel")}
            </button>
            <button
              type="submit"
              disabled={loading}
              className="inline-flex h-11 items-center justify-center gap-2 rounded-lg bg-[var(--theme-primary)] px-5 text-sm font-semibold text-[var(--theme-text-inverse)] shadow-sm transition hover:bg-[var(--theme-primary-hover)] focus:outline-none focus:ring-2 focus:ring-[var(--theme-primary)] focus:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {loading ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Layers3 className="h-4 w-4" />
              )}
              {loading ? autoT("legacy.creating_28ea7667") : autoT("legacy.create_platter_e49fc647")}
            </button>
          </div>
        </form>
      </motion.div>
    </div>
  );
}
