import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  applySetting,
  changedGrant,
  diffValues,
  isLastAdmin,
  newPassword,
  query,
  settingDisabled,
} from "../src/admin/logic.js";
import { fields } from "../src/admin/settings-fields.js";
import messages from "../src/admin-i18n.js";

test("changing a grant preserves all unrelated users and avoids duplicates", () => {
  assert.deepEqual(changedGrant(["b", "a"], "c", true), ["b", "a", "c"]);
  assert.deepEqual(changedGrant(["b", "a"], "a", true), ["b", "a"]);
  assert.deepEqual(changedGrant(["b", "a"], "a", false), ["b"]);
});
test("settings patches omit masked secrets, including on unrelated array changes", () => {
  const original = {
    "models.llm.api_key": "******",
    "pipeline.ocr_languages": ["rus", "eng"],
  };
  assert.deepEqual(diffValues(original, structuredClone(original)), {});
  assert.deepEqual(
    diffValues(original, { ...original, "pipeline.ocr_languages": ["rus"] }),
    { "pipeline.ocr_languages": ["rus"] },
  );
});
test("disabling public access resets anonymous decomposition in the same patch", () => {
  const before = {
    "security.allow_anonymous_search": true,
    "security.allow_anonymous_decomposition": true,
    "channels.summary.enabled": false,
    "channels.summary.default_for_new_kbs": false,
  };
  const values = { ...before };
  applySetting(values, "security.allow_anonymous_search", false);
  assert.deepEqual(diffValues(before, values), {
    "security.allow_anonymous_search": false,
    "security.allow_anonymous_decomposition": false,
  });
  assert.equal(
    settingDisabled("security.allow_anonymous_decomposition", values),
    true,
  );
});
test("disabling a model removes the dependent summary channel and new-base default", () => {
  const values = {
    "channels.vector.enabled": true,
    "channels.summary.enabled": true,
    "models.llm.mode": "api",
    "models.llm.use_summarization": true,
    "channels.summary.default_for_new_kbs": true,
  };
  applySetting(values, "models.llm.mode", "off");
  assert.equal(values["channels.summary.enabled"], false);
  assert.equal(values["channels.summary.default_for_new_kbs"], false);
  assert.equal(settingDisabled("channels.summary.enabled", values), true);
});
test("CSV filters encode names and retain pagination offset zero", () => {
  assert.equal(
    query({ action: "test+action", from: "", to: null, offset: 0 }),
    "?action=test%2Baction&offset=0",
  );
});
test("inactive admins do not make it safe to disable the last admin", () => {
  const last = { role: "ADMIN", is_active: true };
  assert.equal(
    isLastAdmin(last, [last, { role: "ADMIN", is_active: false }]),
    true,
  );
  assert.equal(
    isLastAdmin(last, [last, { role: "ADMIN", is_active: true }]),
    false,
  );
  assert.equal(
    isLastAdmin(last, [
      last,
      { role: "ADMIN", is_active: true, is_service: true },
    ]),
    true,
  );
});
test("generated passwords respect current minimum length and are different", () => {
  assert.equal(newPassword(88).length, 88);
  assert.equal(newPassword(65537).length, 65537);
  assert.notEqual(newPassword(), newPassword());
});
test("all configurable fields have localized controls in both languages", () => {
  for (const k of Object.keys(fields)) {
    for (const lang of ["ru", "en"])
      assert.ok(
        messages[lang].admin["s_" + k.replaceAll(".", "_")],
        lang + ": " + k,
      );
  }
  for (const name of ["Knowledge", "Users", "Settings", "Operations"]) {
    const source = readFileSync(
      new URL("../src/admin/" + name + ".vue", import.meta.url),
      "utf8",
    );
    for (const [, key] of source.matchAll(/\bl\(\s*["']([^"']+)["']\s*\)/g)) {
      assert.ok(messages.en.admin[key], "Missing admin." + key);
    }
  }
});

test("the numeric input ranges match the shipped settings contract", () => {
  const schema = JSON.parse(readFileSync(
    new URL("../../app/schemas/settings.schema.json", import.meta.url), "utf8",
  ));
  for (const [key, rule] of Object.entries(schema.properties)) {
    if (!["integer", "number"].includes(rule.type)) continue;
    assert.equal(fields[key].type, rule.type, key);
    assert.equal(fields[key].min, rule.minimum, key);
    assert.equal(fields[key].max, rule.maximum, key);
  }
});
