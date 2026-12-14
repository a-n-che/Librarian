import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import { api } from "../api.js";

export function useAdmin() {
  const { t, te, locale } = useI18n();
  const error = ref("");
  const noticeKey = ref("");
  const notice = computed(() => noticeKey.value ? t("admin." + noticeKey.value) : "");
  const pending = ref(0);
  const busy = computed(() => pending.value > 0);
  const label = (key, values = {}) => t("admin." + key, values);
  const valueLabel = (value) =>
    value == null ? "—" : te("admin." + value) ? label(value) : String(value);
  function date(value) {
    if (!value) return "—";
    return new Intl.DateTimeFormat(locale.value, {
      dateStyle: "short",
      timeStyle: "short",
    }).format(new Date(value));
  }
  async function run(fn, message = "") {
    error.value = "";
    noticeKey.value = "";
    pending.value++;
    try {
      await fn();
      if (message) noticeKey.value = message;
    } catch (exception) {
      error.value = exception.message || label("failed");
    } finally {
      pending.value--;
    }
  }
  const getVersioned = async (path) => {
    let etag = "";
    const body = await api(path, {
      onResponse: (r) => {
        etag = r.headers.get("ETag") || "";
      },
    });
    return { body, etag };
  };
  const updateVersioned = (path, body, etag) =>
    api(path, {
      method: "PATCH",
      body,
      headers: etag ? { "If-Match": etag } : {},
    });
  return {
    label,
    valueLabel,
    date,
    run,
    error,
    notice,
    pending,
    busy,
    getVersioned,
    updateVersioned,
  };
}
