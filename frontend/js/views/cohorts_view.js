import { api } from "../api.js";
const { ref, onMounted } = Vue;
export const CohortsView = {
  setup() {
    const items = ref([]); const members = ref([]);
    const cohortId = ref(1);
    const memberForm = ref({ subject_key: "u-new-01" });
    const err = ref(""); const msg = ref(""); const ledger = ref(null);
    async function reload() {
      items.value = (await api("/api/cohorts")).items || [];
      await loadMembers();
    }
    async function loadMembers() {
      const res = await api(`/api/cohorts/${cohortId.value}/members`);
      members.value = res.items || [];
      ledger.value = res.ledger || null;
    }
    async function addMember() {
      err.value = ""; msg.value = "";
      try {
        const res = await api(`/api/cohorts/${cohortId.value}/members`, { method: "POST", body: JSON.stringify(memberForm.value) });
        ledger.value = res.ledger || null;
        msg.value = `已入册：${res.subject_key}（求值联查成员表）`;
        await reload();
      } catch (e) { err.value = e.message || String(e); }
    }
    onMounted(reload);
    return { items, members, cohortId, memberForm, err, msg, ledger, reload, loadMembers, addMember };
  },
  template: `
  <div class="grid">
    <div class="panel span-5">
      <h2>人群</h2>
      <table><thead><tr><th>码</th><th>标题</th><th>人数</th></tr></thead>
      <tbody><tr v-for="it in items" :key="it.id"><td>{{ it.code }}</td><td>{{ it.title }}</td><td>{{ it.member_count }}</td></tr></tbody></table>
      <div class="field" style="margin-top:1rem"><label>查看人群 ID</label><input type="number" v-model.number="cohortId" /></div>
      <button class="btn secondary" @click="loadMembers">加载成员</button>
      <div class="hint" v-if="ledger" style="margin-top:0.8rem">
        账实：成员表 {{ ledger.live_member_count }} / 声明 {{ ledger.declared_member_count }} ·
        <span :class="{'danger': !ledger.ledger_consistent}">{{ ledger.ledger_consistent ? '相符' : '不符' }}</span>
      </div>
    </div>
    <div class="panel span-7">
      <h2>成员</h2>
      <p class="hint">甲路径：成员行与人数同事务落库，同人群写入互斥；求值命中联查成员表。</p>
      <div class="field"><label>主体键</label><input v-model="memberForm.subject_key" /></div>
      <button class="btn" @click="addMember">加入人群</button>
      <p class="muted" v-if="msg">{{ msg }}</p>
      <div class="err" v-if="err">{{ err }}</div>
      <table style="margin-top:0.8rem"><thead><tr><th>ID</th><th>主体键</th></tr></thead>
      <tbody><tr v-for="m in members" :key="m.id"><td>{{ m.id }}</td><td>{{ m.subject_key }}</td></tr></tbody></table>
    </div>
  </div>`
};
