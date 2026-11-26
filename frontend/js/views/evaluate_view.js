import { api } from "../api.js";
const { ref, onMounted } = Vue;
export const EvaluateView = {
  setup() {
    const form = ref({ flag_key: "checkout.new_pay", env_code: "prod", subject_key: "u-1001" });
    const result = ref(null); const board = ref(null); const err = ref("");
    async function reloadBoard() { board.value = await api("/api/evaluate/board"); }
    async function run() {
      err.value = "";
      try { result.value = await api("/api/evaluate", { method: "POST", body: JSON.stringify(form.value) }); }
      catch (e) { err.value = e.message || String(e); }
    }
    function readinessLabel(r) {
      if (r.readiness === "ready") return "已齐套";
      if (r.readiness === "pending_promote") return "影子待升正";
      return "旧快照否决";
    }
    onMounted(reloadBoard);
    return { form, result, board, err, run, reloadBoard, readinessLabel };
  },
  template: `
  <div class="grid">
    <div class="panel span-5">
      <h2>在线求值</h2>
      <div class="field"><label>开关键</label><input v-model="form.flag_key" /></div>
      <div class="field"><label>环境</label>
        <select v-model="form.env_code"><option>dev</option><option>staging</option><option>prod</option></select>
      </div>
      <div class="field"><label>主体键</label><input v-model="form.subject_key" /></div>
      <button class="btn" @click="run">求值</button>
      <p class="hint">命中人群时联查成员表（member_source=cohort_members），不读快照列。</p>
      <div class="err" v-if="err">{{ err }}</div>
      <pre v-if="result" style="margin-top:0.8rem">{{ result }}</pre>
    </div>
    <div class="panel span-7">
      <h2>正式规则板</h2>
      <p class="hint">齐套须成员表账实且无待升正影子；旧快照否决不得报已齐套。</p>
      <table v-if="board">
        <thead><tr><th>开关</th><th>环境</th><th>类型</th><th>%</th><th>版本</th><th>人群</th><th>齐套</th></tr></thead>
        <tbody>
          <tr v-for="(r,i) in board.rules" :key="i">
            <td>{{ r.flag_key }}</td><td>{{ r.env_code }}</td><td>{{ r.kind }}</td><td>{{ r.percent }}</td><td>v{{ r.version }}</td>
            <td>{{ r.cohort_id ? ('#'+r.cohort_id+' 成员 '+r.live_member_count) : '—' }}</td>
            <td>
              <span class="pill" :class="{'danger': !r.ready}">{{ readinessLabel(r) }}</span>
              <span class="muted" v-if="r.open_member_shadows"> · 影子{{ r.open_member_shadows }}</span>
            </td>
          </tr>
        </tbody>
      </table>
      <button class="btn secondary" style="margin-top:0.7rem" @click="reloadBoard">刷新</button>
    </div>
  </div>`
};
