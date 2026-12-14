export const pageSize = 50;

export function query(filters) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== "" && value !== null && value !== undefined)
      params.set(key, String(value));
  }
  return params.size ? "?" + params : "";
}

export function diffValues(original, draft) {
  return Object.fromEntries(
    Object.entries(draft).filter(
      ([key, value]) => JSON.stringify(value) !== JSON.stringify(original[key]),
    ),
  );
}

export function changedGrant(ids, target, enabled) {
  const next = new Set(ids);
  if (enabled) next.add(target);
  else next.delete(target);
  return [...next];
}

export function newPassword(length = 22) {
  const alphabet =
    "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_";
  const result = [];
  const threshold = 256 - (256 % alphabet.length);
  while (result.length < length) {
    // Web Crypto permits at most 65,536 bytes per call.
    const bytes = crypto.getRandomValues(
      new Uint8Array(Math.min(65536, length - result.length)),
    );
    for (const value of bytes) {
      if (value < threshold && result.length < length)
        result.push(alphabet[value % alphabet.length]);
    }
  }
  return result.join("");
}

export function isLastAdmin(user, users) {
  return (
    user?.role === "ADMIN" &&
    user.is_active &&
    !user.is_service &&
    users.filter(
      (item) => item.role === "ADMIN" && item.is_active && !item.is_service,
    ).length === 1
  );
}

export function settingDisabled(key, values) {
  if (key === "security.allow_anonymous_decomposition")
    return !values["security.allow_anonymous_search"];
  if (key === "channels.summary.enabled")
    return (
      !values["channels.vector.enabled"] ||
      values["models.llm.mode"] === "off" ||
      !values["models.llm.use_summarization"]
    );
  if (key === "channels.summary.default_for_new_kbs")
    return !values["channels.summary.enabled"];
  return false;
}

export function unavailableJobComponents(components, operation) {
  const needed =
    operation === "reindex"
      ? ["queue", "workers_index"]
      : ["queue", "workers_convert", "workers_index"];
  return needed.filter(
    (name) =>
      !components?.some((item) => item.name === name && item.state === "ok"),
  );
}

export function applySetting(values, key, value) {
  values[key] = value;
  for (const dependent of [
    "security.allow_anonymous_decomposition",
    "channels.summary.enabled",
    "channels.summary.default_for_new_kbs",
  ]) {
    if (settingDisabled(dependent, values)) values[dependent] = false;
  }
}

export const auditActions = [
  "login",
  "login_failed",
  "login_blocked",
  "logout",
  "setup_completed",
  "kb_create",
  "kb_update",
  "kb_rescan",
  "kb_reindex",
  "kb_delete",
  "kb_publish",
  "kb_unpublish",
  "permission_grant",
  "permission_revoke",
  "user_create",
  "user_update",
  "user_block",
  "user_unblock",
  "user_delete",
  "key_generate",
  "key_show",
  "key_show_admin",
  "key_revoke",
  "password_change",
  "password_reset",
  "settings_change",
  "reprocess_file",
  "audit_export",
  "error_ignore",
  "error_resolve",
  "auth_denied",
];
