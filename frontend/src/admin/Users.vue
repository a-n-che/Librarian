<script setup>
import { computed, ref, watch, onBeforeUnmount } from "vue";
import { useRoute, useRouter } from "vue-router";
import { api, session } from "../api.js";
import { useAdmin } from "./useAdmin.js";
import { changedGrant, diffValues, isLastAdmin, newPassword } from "./logic.js";
import UiIcon from "../components/UiIcon.vue";
import Feedback from "./Feedback.vue";
import UserActivity from "./UserActivity.vue";

const route = useRoute(),
  router = useRouter();
const {
  label: l,
  valueLabel: v,
  date,
  run,
  busy,
  error,
  notice,
  getVersioned,
  updateVersioned,
} = useAdmin();
const base = "/api/admin/users";
const items = ref([]),
  bases = ref([]),
  user = ref(null),
  draft = ref({}),
  filter = ref(""),
  role = ref(""),
  status = ref("");
const secret = ref(""),
  section = ref("main"),
  keyId = ref(""),
  showPassword = ref(false),
  passwordLength = ref(1),
  requestBytes = ref(null);
const id = computed(
  () => route.params.id || route.path.match(/\/users\/([^/]+)/)?.[1] || "",
);
const creating = computed(() => id.value === "new");
const filtered = computed(() =>
  items.value.filter(
    (u) =>
      (!role.value || role.value === u.role) &&
      (!status.value || u.is_active === (status.value === "active")) &&
      (u.username + " " + u.full_name)
        .toLocaleLowerCase()
        .includes(filter.value.toLocaleLowerCase()),
  ),
);
const protectedAdmin = computed(() => isLastAdmin(user.value, items.value));
const patch = computed(() => {
  const changes = diffValues(user.value || {}, draft.value);
  if (!changes.password) delete changes.password;
  return changes;
});
let epoch = 0;
onBeforeUnmount(() => {
  ++epoch;
  secret.value = "";
  draft.value.password = "";
});
async function fetchDetail(selected, request, resetForm = true) {
  let key = "";
  const u = await api(base + "/" + selected, {
    onResponse: (r) => {
      key = r.headers.get("X-API-Key-Id") || "";
    },
  });
  if (epoch !== request) return;
  user.value = u;
  keyId.value = key;
  if (!resetForm) return;
  draft.value = {
    full_name: u.full_name,
    role: u.role,
    is_active: u.is_active,
    password: "",
    must_change_password: u.must_change_password,
  };
}
async function load() {
  const selected = id.value,
    request = ++epoch;
  secret.value = "";
  section.value = "main";
  showPassword.value = false;
  keyId.value = "";
  user.value = null;
  draft.value = {
    username: "",
    full_name: "",
    role: "USER",
    password: "",
    must_change_password: true,
    is_service: false,
  };
  await run(async () => {
    const [all, kbs, settings] = await Promise.all([
      api(base, {
        onResponse: (r) => {
          requestBytes.value =
            Number(r.headers.get("X-Librarian-Max-Request-Bytes")) || null;
        },
      }),
      api("/api/admin/kbs"),
      api("/api/admin/settings"),
    ]);
    if (request !== epoch) return;
    items.value = all;
    bases.value = kbs;
    passwordLength.value = settings["security.password_min_length"] ?? 1;
    if (!selected) {
      if (all.length) await router.replace("/admin/users/" + all[0].id);
      return;
    }
    if (selected !== "new") await fetchDetail(selected, request);
  });
}
watch(id, load, { immediate: true });
async function save() {
  const selected = id.value,
    request = epoch;
  const body = creating.value ? { ...draft.value } : { ...patch.value };
  if (creating.value) {
    body.generate_password = !body.password;
    if (!body.password) delete body.password;
  } else {
    if (!body.password) delete body.password;
    if (
      user.value.is_active &&
      body.is_active === false &&
      !window.confirm(l("blockWarning"))
    )
      return;
  }
  await run(async () => {
    if (creating.value) {
      const u = await api(base, { method: "POST", body });
      if (request === epoch) await router.push("/admin/users/" + u.id);
    } else {
      await api(base + "/" + selected, { method: "PATCH", body });
      if (request !== epoch) return;
      await fetchDetail(selected, request);
      items.value = await api(base);
      showPassword.value = false;
    }
  }, "saved");
}
function generate() {
  const length = Math.max(22, passwordLength.value);
  const username = draft.value.username || user.value?.username || "";
  const envelope = new TextEncoder().encode(
    JSON.stringify({ username, password: "" }),
  );
  if (requestBytes.value && length > requestBytes.value - envelope.byteLength) {
    error.value = l("passwordExceedsRequest");
    return;
  }
  draft.value.password = newPassword(length);
  showPassword.value = true;
}
async function remove() {
  if (
    !window.confirm(l("deleteUserWarning") + " «" + user.value.username + "»?")
  )
    return;
  await run(async () => {
    await api(base + "/" + id.value, { method: "DELETE" });
    await router.push("/admin/users");
  }, "deleted");
}
async function keyAction(act) {
  if (
    (act === "delete" || (act === "generate" && user.value.key_prefix)) &&
    !window.confirm(l("keyWarning"))
  )
    return;
  secret.value = "";
  const selected = id.value,
    req = epoch;
  await run(async () => {
    if (act === "show") {
      const data = await api(base + "/" + selected + "/key");
      if (req === epoch) secret.value = data.value;
      return;
    }
    if (act === "generate")
      await api(base + "/" + selected + "/keys", { method: "POST" });
    else await api("/api/admin/keys/" + keyId.value, { method: "DELETE" });
    await fetchDetail(selected, req, false);
  });
}
async function grant(kb, e) {
  const target = id.value,
    value = e.target.checked,
    req = epoch;
  const before = user.value.kb_ids || [];
  user.value.kb_ids = changedGrant(before, kb.id, value);
  let saved = false;
  await run(async () => {
    const path = "/api/admin/kbs/" + kb.id;
    const { body, etag } = await getVersioned(path);
    if (!Array.isArray(body.permitted_user_ids))
      throw new Error(l("aclUnavailable"));
    await updateVersioned(
      path,
      {
        permitted_user_ids: changedGrant(
          body.permitted_user_ids,
          target,
          value,
        ),
      },
      etag,
    );
    saved = true;
  }, "saved");
  if (!saved && req === epoch) user.value.kb_ids = before;
}
</script>
<template>
  <Teleport to="#section-nav"
    ><div class="admin-nav">
      <h2>{{ l("users") }}</h2>
      <RouterLink class="btn primary" to="/admin/users/new">{{
        l("newUser")
      }}</RouterLink>
      <label>{{ l("findName") }}<input type="search" v-model="filter" /></label>
      <div class="admin-split">
        <label
          >{{ l("role")
          }}<select v-model="role">
            <option value="">{{ l("all") }}</option>
            <option v-for="r in ['ADMIN', 'USER']" :key="r" :value="r">
              {{ v(r) }}
            </option>
          </select></label
        >
        <label
          >{{ l("status")
          }}<select v-model="status">
            <option value="">{{ l("all") }}</option>
            <option value="active">{{ l("active") }}</option>
            <option value="blocked">{{ l("blocked") }}</option>
          </select></label
        >
      </div>
      <RouterLink
        v-for="u in filtered"
        :key="u.id"
        :to="'/admin/users/' + u.id"
        class="admin-nav-item"
        ><strong
          ><span :title="v(u.role)"
            ><UiIcon :name="u.role === 'ADMIN' ? 'key' : 'user'" /></span
          >{{ u.full_name }}</strong
        ><small
          >{{ u.username }} · {{ v(u.role) }} ·
          {{ l(u.is_active ? "active" : "blocked") }}</small
        ><small
          >{{ l("lastLogin") }} · {{ date(u.last_login_at) }}</small
        ></RouterLink
      >
      <p v-if="!filtered.length">{{ l("empty") }}</p>
    </div></Teleport
  >
  <header class="admin-heading">
    <h1>{{ creating ? l("newUser") : user?.full_name || l("users") }}</h1>
  </header>
  <Feedback :error="error" :notice="notice" :busy="busy" /><button
    v-if="error && !user && !creating"
    @click="load"
  >
    {{ l("retry") }}
  </button>
  <nav v-if="user" class="admin-tabs" :aria-label="l('sections')">
    <button
      v-for="key in ['main', 'userBases', 'userActivity']"
      :key="key"
      type="button"
      :aria-current="section === key ? 'page' : undefined"
      @click="
        section = key;
        secret = '';
      "
    >
      {{ l(key) }}
    </button>
  </nav>
  <form
    v-if="creating || (user && section === 'main')"
    id="user-edit-form"
    class="admin-form"
    @submit.prevent="save"
  >
    <label
      >{{ l("username")
      }}<input
        v-if="creating"
        v-model.trim="draft.username"
        required
        autocomplete="off" /><input v-else :value="user.username" readonly
    /></label>
    <label
      >{{ l("fullName") }}<input required v-model.trim="draft.full_name"
    /></label>
    <label
      >{{ l("role")
      }}<select v-model="draft.role" :disabled="protectedAdmin">
        <option value="USER">{{ v("USER") }}</option>
        <option value="ADMIN">{{ v("ADMIN") }}</option>
      </select></label
    >
    <label v-if="creating" class="admin-check"
      ><input type="checkbox" v-model="draft.is_service" />{{
        l("serviceUser")
      }}</label
    >
    <label v-else class="admin-check"
      ><input
        type="checkbox"
        v-model="draft.is_active"
        :disabled="protectedAdmin"
      />{{ l("active") }}</label
    >
    <p v-if="protectedAdmin">{{ l("lastAdmin") }}</p>
    <p v-if="!creating && user.is_service">{{ l("serviceUser") }}</p>
    <template v-if="!(creating ? draft.is_service : user.is_service)">
      <label
        >{{ l(creating ? "password" : "newPassword")
        }}<input
          :type="showPassword ? 'text' : 'password'"
          autocomplete="new-password"
          :required="creating"
          :minlength="passwordLength"
          v-model="draft.password"
      /></label>
      <div class="admin-actions">
        <button type="button" @click="generate">{{ l("generate") }}</button
        ><button
          v-if="draft.password"
          type="button"
          @click="showPassword = !showPassword"
        >
          {{ l(showPassword ? "hide" : "show") }}
        </button>
      </div>
      <label class="admin-check"
        ><input type="checkbox" v-model="draft.must_change_password" />{{
          l("mustChange")
        }}</label
      ></template
    >
  </form>
  <Teleport v-if="creating || user" defer to="#workspace-actions">
    <footer class="admin-work admin-actionbar">
      <button
        v-if="creating || section === 'main'"
        form="user-edit-form"
        type="submit"
        class="btn primary"
        :disabled="busy || (!creating && !Object.keys(patch).length)"
      >
        {{ l(creating ? "create" : "save") }}
      </button>
      <button
        v-if="user"
        class="danger"
        :disabled="
          busy || protectedAdmin || session.me?.username === user.username
        "
        @click="remove"
      >
        {{ l("delete") }}
      </button>
    </footer>
  </Teleport>
  <template v-if="user"
    ><section v-if="section === 'main'" class="admin-card">
      <h2>{{ l("apiKey") }}</h2>
      <p>
        {{ user.key_prefix || l("noKey") }}
        <span v-if="!user.is_active">· {{ l("blocked") }}</span>
      </p>
      <div class="admin-actions">
        <button :disabled="busy" @click="keyAction('generate')">
          {{ l("generate") }}
        </button>
        <button
          v-if="!secret"
          :disabled="busy || !user.key_prefix"
          @click="keyAction('show')"
        >
          {{ l("show") }}
        </button>
        <button v-else @click="secret = ''">{{ l("hide") }}</button
        ><button :disabled="busy || !keyId" @click="keyAction('delete')">
          {{ l("revoke") }}
        </button>
      </div>
      <p v-if="secret">
        <code>{{ secret }}</code>
      </p>
    </section>
    <fieldset v-if="section === 'userBases'" class="admin-card">
      <legend>{{ l("access") }}</legend>
      <p v-if="user.role === 'ADMIN'">{{ l("adminAllBases") }}</p>
      <label v-for="kb in bases" :key="kb.id" class="admin-check"
        ><input
          type="checkbox"
          :checked="
            user.role === 'ADMIN' ||
            kb.is_public ||
            user.kb_ids?.includes(kb.id)
          "
          :disabled="busy || user.role === 'ADMIN' || kb.is_public"
          @change="grant(kb, $event)"
        />{{ kb.name }}
        <small v-if="kb.is_public">{{ l("public") }}</small></label
      >
    </fieldset>
    <UserActivity
      v-if="section === 'userActivity'"
      :key="user.id"
      :user-id="user.id"
    />
    <p v-if="section === 'main'">
      {{ l("lastLogin") }} · {{ date(user.last_login_at) }}
    </p>
    <p v-if="section === 'main' && user.created_at">
      {{ l("createdAt") }} · {{ date(user.created_at) }}
    </p></template
  >
</template>
