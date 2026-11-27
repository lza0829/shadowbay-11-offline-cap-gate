import React, { useCallback, useEffect, useRef, useState } from "react";
import { get, post } from "../api.js";

const DEV = "dev-bay-01";

// 把后端 4xx 文本里的 detail 抠出来，配置非法时给运维看得懂的提示。
function 错误文(e) {
  const raw = String(e?.message || e);
  try {
    const j = JSON.parse(raw.replace(/^Error:\s*/, ""));
    if (j?.detail) return typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
  } catch {
    /* 不是 JSON 就用原文 */
  }
  return raw;
}

function 令号({ id, onPick }) {
  if (!id) return <span className="淡">—</span>;
  return (
    <span className="令号链" title="点击在指令廊口径中查该令" onClick={() => onPick?.(id)}>
      {id}
    </span>
  );
}

function 报告视图({ title, data, onPick }) {
  if (!data) return null;
  // 对照接口返回 { 满拒_容量1: report, ... }；单报告直接是 report。
  const groups = data.断言
    ? [[title || "超限自动化", data]]
    : Object.entries(data).map(([k, r]) => [k, r]);

  return (
    <div className="闸卡" style={{ marginTop: "1rem" }}>
      <h3>
        自动化报告 <span className="tag">{title || "PRESET"}</span>
      </h3>
      {groups.map(([name, r]) => (
        <div key={name} style={{ marginBottom: "0.9rem" }}>
          <div className="行" style={{ marginBottom: "0.3rem" }}>
            <strong>{name}</strong>
            <span className={`徽章 ${r.策略 === "挤最旧" ? "挤" : "拒"}`}>{r.策略}</span>
            <span className="小注">
              容量 {r.容量} · 连发 {r.条数} · 积压 {r.当前积压}
            </span>
            <span className={r.全部通过 ? "好" : "坏"} style={{ fontWeight: 700 }}>
              {r.全部通过 ? "全部通过 ✓" : "存在失败 ✗"}
            </span>
          </div>
          <div className="裁决串">
            {(r.处置序列 || []).map((d, i) => (
              <span key={i} className={`令芯片 ${d === "拒" ? "拒" : d === "挤" ? "挤" : "入"}`}>
                {i + 1}·{d}
              </span>
            ))}
          </div>
          {(r.被挤令号 || []).length > 0 && (
            <div className="小注" style={{ margin: "0.25rem 0" }}>
              被挤令（点击核查）：
              {r.被挤令号.map((id) => (
                <span key={id} style={{ marginRight: "0.6rem" }}>
                  <令号 id={id} onPick={onPick} />
                </span>
              ))}
            </div>
          )}
          <ul className="断言表">
            {(r.断言 || []).map((a, i) => (
              <li key={i}>
                <span className={a.通过 ? "pk" : "fl"}>{a.通过 ? "✓" : "✗"}</span>
                <span>{a.名}</span>
                {a.细节 ? <span className="细节">{a.细节}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

export default function 断线补投() {
  const [gate, setGate] = useState(null);
  const [rows, setRows] = useState([]);
  const [events, setEvents] = useState([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");
  const [capInput, setCapInput] = useState("3");
  const [polInput, setPolInput] = useState("满则拒");
  const [burstN, setBurstN] = useState(5);
  const [batch, setBatch] = useState([]);
  const [report, setReport] = useState(null); // {title,data}
  const [detail, setDetail] = useState(null);
  const [busy, setBusy] = useState(false);
  const timer = useRef(null);

  const 刷 = useCallback(async () => {
    try {
      const [g, t, ev] = await Promise.all([
        get("/离线容量闸"),
        get("/补投条"),
        get("/闸口事件?limit=8").catch(() => []),
      ]);
      setGate(g);
      setRows(Array.isArray(t) ? t : []);
      setEvents(Array.isArray(ev) ? ev : ev?.事件 || []);
      setErr("");
    } catch (e) {
      setErr(错误文(e));
    }
  }, []);

  useEffect(() => {
    刷();
    timer.current = setInterval(刷, 4000);
    return () => clearInterval(timer.current);
  }, [刷]);

  // 首次拿到配置时同步表单（仅一次/外部热更后也可由“读取当前”按钮同步）。
  useEffect(() => {
    if (gate?.容量 != null) setCapInput(String(gate.容量));
    if (gate?.策略) setPolInput(gate.策略);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [gate?.热更序号]);

  const 确保设备 = useCallback(
    () =>
      post("/设备册", { 设备键: DEV, 别名: "湾口探针甲" }).catch(() =>
        post("/设备册", { 设备键: DEV, 别名: "湾口探针甲" }).catch(() => null)
      ),
    []
  );

  const 断线 = useCallback(async () => {
    await 确保设备();
    try {
      await post("/设备册/断线", { 设备键: DEV });
      setMsg("设备已置为离线；此后下发都过容量闸");
    } catch (e) {
      setMsg("断线：" + 错误文(e));
    }
    刷();
  }, [确保设备, 刷]);

  const 存配置 = useCallback(async () => {
    setErr("");
    try {
      const v = await post("/容量配置", { 容量: Number(capInput), 策略: polInput });
      setGate(v);
      setMsg(`容量配置已热更新：容量=${v.容量}，策略=${v.策略}（序号 ${v.热更序号}）`);
      刷();
    } catch (e) {
      setErr("热更新被拒（失败闭，旧配置仍生效）：" + 错误文(e));
    }
  }, [capInput, polInput, 刷]);

  const 连发 = useCallback(
    async (n) => {
      setBusy(true);
      setErr("");
      setBatch([]);
      try {
        await 确保设备();
        await post("/设备册/断线", { 设备键: DEV }).catch(() => null);
        const out = [];
        for (let i = 0; i < n; i++) {
          // 逐条真实下发；容量满时后端返回 200 + in-band 拒/挤裁决，绝不前端拦截。
          const v = await post("/指令廊/下发", {
            设备键: DEV,
            动作: `断线连发${i + 1}`,
            载荷: { i: i + 1, at: Date.now() },
          });
          out.push(v);
          setBatch([...out]);
        }
        setMsg(`已真实连发 ${n} 条离线令，处置序列：${out.map((v) => v.处置).join(" ")}`);
      } catch (e) {
        setErr("连发中断：" + 错误文(e));
      } finally {
        setBusy(false);
        刷();
      }
    },
    [确保设备, 刷]
  );

  const 重连补投 = useCallback(async () => {
    try {
      const x = await post("/设备册/重连补投", { 设备键: DEV });
      setMsg(`重连补投完成：补投 ${x?.补投数 ?? "若干"} 条，水位归零`);
      刷();
    } catch (e) {
      setErr(错误文(e));
    }
  }, [刷]);

  const 跑预置 = useCallback(
    async (path, body, title) => {
      setBusy(true);
      setErr("");
      try {
        const data = await post(path, body || {});
        setReport({ title, data });
        setMsg(`预置「${title}」执行完毕`);
        刷();
      } catch (e) {
        setErr("预置执行失败：" + 错误文(e));
      } finally {
        setBusy(false);
      }
    },
    [刷]
  );

  const 查令 = useCallback(
    async (id) => {
      try {
        const d = await get(`/指令廊/${id}`);
        setDetail(d);
      } catch (e) {
        setErr("查令失败：" + 错误文(e));
      }
    },
    []
  );

  const n = gate?.当前积压 ?? 0;
  const cap = gate?.容量 ?? 3;
  const pct = cap > 0 ? Math.min(100, Math.round((n / cap) * 100)) : 100;
  const level = n >= cap ? "满" : pct >= 70 ? "警" : "";

  return (
    <div>
      <h2 className="题">断线补投 · 离线容量闸</h2>
      <p className="述">
        离线队列以「补投条·积压」为唯一计数口径，与指令廊同票同源。到容量后：
        <b className="坏"> 满则拒</b> 直接拒令不删旧条，或
        <b className="作废"> 挤最旧</b> 作废最旧积压腾位并在廊里留作废原因。
        闸在后端，满员时仍可继续点“下发”，由闸口给出拒/挤裁决。
      </p>

      {err && <p className="闸提示 bad">⚠ {err}</p>}
      {msg && <p className="闸提示 ok">{msg}</p>}

      <div className="闸网格">
        {/* ------------------------------------------------------------ 水位 */}
        <section className="闸卡">
          <h3>
            容量水位 <span className="tag">GATE LEVEL</span>
            {gate?.策略 && (
              <span style={{ marginLeft: "auto" }}>
                <span className={`徽章 ${gate.策略 === "挤最旧" ? "挤" : "拒"}`}>{gate.策略}</span>
              </span>
            )}
          </h3>
          <div className={`水位数 ${level}`}>
            <b>{n}</b>
            <small> / {cap} 条积压</small>
          </div>
          <div className="水位槽">
            <div className={`水位填 ${level}`} style={{ width: `${pct}%` }} />
          </div>
          <div className="水位尺">
            <span>0</span>
            <span>
              剩余 {gate?.剩余容量 ?? Math.max(cap - n, 0)} · {pct}%
            </span>
            <span>{cap}</span>
          </div>
          <p className="闸提示">
            valid={String(gate?.valid)} · 已满={String(gate?.已满)} · 同源={String(gate?.同源)}
            {gate?.热更序号 != null ? ` · 热更序号 #${gate.热更序号}` : ""}
          </p>
          <div className="行" style={{ marginTop: "0.7rem", marginBottom: 0 }}>
            <button className="铜钮" onClick={断线}>
              模拟设备断线
            </button>
            <button className="主钮" onClick={重连补投}>
              重连并补投
            </button>
            <button onClick={刷}>刷新水位</button>
          </div>
        </section>

        {/* ------------------------------------------------------------ 热配置 */}
        <section className="闸卡">
          <h3>
            容量配置（可热更新） <span className="tag">HOT CONFIG</span>
          </h3>
          <div className="配置行">
            <label>容量</label>
            <input
              type="number"
              min={0}
              value={capInput}
              onChange={(e) => setCapInput(e.target.value)}
            />
            <label>策略</label>
            <select value={polInput} onChange={(e) => setPolInput(e.target.value)}>
              <option value="满则拒">满则拒（拒新令）</option>
              <option value="挤最旧">挤最旧（作废最旧）</option>
            </select>
            <button className="主钮" onClick={存配置}>
              热更新配置
            </button>
          </div>
          <p className="小注">
            下调容量若低于当前积压，后端会立即把最旧多余积压收缩作废并留痕，保证热更后仍不超容。
            非法容量/策略会被 4xx 拒绝（失败闭），旧配置继续生效。
          </p>

          <h3 style={{ marginTop: "0.9rem" }}>
            手动断线连发 <span className="tag">LIVE FIRE</span>
          </h3>
          <div className="配置行">
            <label>条数</label>
            <input
              type="number"
              min={1}
              value={burstN}
              onChange={(e) => setBurstN(Math.max(1, Number(e.target.value) || 1))}
            />
            <button className="铜钮" disabled={busy} onClick={() => 连发(burstN)}>
              {busy ? "连发中…" : `真实连发 ${burstN} 条`}
            </button>
            <span className="小注">满员也能点——闸口会真判拒/挤，而非前端藏按钮。</span>
          </div>
          {batch.length > 0 && (
            <>
              <div className="裁决串">
                {batch.map((v, i) => (
                  <span
                    key={i}
                    className={`令芯片 ${v.处置 === "拒" ? "拒" : v.处置 === "挤" ? "挤" : "入"}`}
                    title={v.说明}
                  >
                    {i + 1}:{v.处置}
                    {v.valid === false ? "·✗" : ""}
                  </span>
                ))}
              </div>
              <div className="小注">
                最近裁决核心字段 → 容量 {batch[batch.length - 1]?.容量} · 当前积压{" "}
                {batch[batch.length - 1]?.当前积压} · 处置 {batch[batch.length - 1]?.处置} · valid{" "}
                {String(batch[batch.length - 1]?.valid)} · 相关令号{" "}
                {(batch[batch.length - 1]?.相关令号 || []).map((id) => (
                  <span key={id} style={{ marginRight: 4 }}>
                    <令号 id={id} onPick={查令} />
                  </span>
                ))}
              </div>
            </>
          )}
        </section>
      </div>

      {/* ------------------------------------------------------------ 预置自动化 */}
      <section className="闸卡">
        <h3>
          超限预置 · 容量 1 / 3 × 满拒 / 挤旧 <span className="tag">PRESETS</span>
        </h3>
        <div className="钮群">
          <button
            className="幽钮"
            onClick={() => 跑预置("/演示/容量闸/容量1", { 策略: "满则拒" }, "容量1 · 满则拒")}
          >
            容量1 · 第二条应拒
          </button>
          <button
            className="幽钮"
            onClick={() => 跑预置("/演示/容量闸/容量1", { 策略: "挤最旧" }, "容量1 · 挤最旧")}
          >
            容量1 · 第二条挤掉第一条
          </button>
          <button
            className="幽钮"
            onClick={() => 跑预置("/演示/容量闸/容量3", { 策略: "满则拒" }, "容量3 · 满则拒")}
          >
            容量3 · 连发5 · 满拒
          </button>
          <button
            className="幽钮"
            onClick={() => 跑预置("/演示/容量闸/容量3", { 策略: "挤最旧" }, "容量3 · 连发5 · 挤旧")}
          >
            容量3 · 连发5 · 挤旧
          </button>
          <button
            className="主钮"
            onClick={() => 跑预置("/演示/容量闸/对照", {}, "满拒 vs 挤旧 · 容量1/3 对照")}
          >
            跑四组对照（被挤令可查性）
          </button>
        </div>
        <p className="小注" style={{ marginTop: "0.5rem" }}>
          这些按钮调用后端物化的自动化接口：清空全局队列 → 设容量/策略 → 断线 → 连发超限 →
          回读指令廊与补投条并逐条断言。
        </p>
        {report && <报告视图 title={report.title} data={report.data} onPick={查令} />}
      </section>

      {/* ------------------------------------------------------------ 令详情 */}
      {detail && (
        <section className="闸卡" style={{ marginTop: "1rem" }}>
          <h3>
            指令核查 <span className="tag">GALLERY</span>
            <span style={{ marginLeft: "auto" }}>
              <button className="幽钮" onClick={() => setDetail(null)}>
                关闭
              </button>
            </span>
          </h3>
          <div className="行" style={{ marginBottom: "0.3rem" }}>
            <令号 id={detail.令号} />
            <span
              className={
                detail.状态 === "拒令"
                  ? "徽章 拒"
                  : detail.状态 === "作废"
                  ? "徽章 挤"
                  : detail.状态 === "送达"
                  ? "徽章 入"
                  : "徽章 配"
              }
            >
              {detail.状态}
            </span>
          </div>
          <div className="裁决详情">{detail.说明 || "（无说明）"}</div>
        </section>
      )}

      {/* ------------------------------------------------------------ 补投条同票 */}
      <h3 className="题" style={{ fontSize: "1.05rem", marginTop: "1.4rem" }}>
        补投条（容量计数同票）
      </h3>
      <table>
        <thead>
          <tr>
            <th>条号</th>
            <th>序</th>
            <th>令号</th>
            <th>状态</th>
            <th>处置说明 / 作废原因</th>
            <th>入条</th>
            <th>补投</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && (
            <tr>
              <td colSpan={7} className="淡">
                暂无补投条。
              </td>
            </tr>
          )}
          {rows.map((r) => (
            <tr key={r.条号}>
              <td className="淡">{r.条号}</td>
              <td>{r.序}</td>
              <td>
                <令号 id={r.令号} onPick={查令} />
              </td>
              <td
                className={
                  r.状态 === "已补"
                    ? "好"
                    : r.状态 === "作废"
                    ? "作废"
                    : r.状态 === "积压"
                    ? ""
                    : "淡"
                }
              >
                {r.状态}
              </td>
              <td className="淡" style={{ maxWidth: 320 }}>
                {r.处置说明 || "—"}
              </td>
              <td className="淡">{r.入条时}</td>
              <td className="淡">{r.补投时 || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {/* ------------------------------------------------------------ 最近闸口事件 */}
      <h3 className="题" style={{ fontSize: "1.05rem", marginTop: "1.4rem" }}>
        最近闸口事件（留痕）
      </h3>
      <table>
        <thead>
          <tr>
            <th>时</th>
            <th>处置</th>
            <th>valid</th>
            <th>容量</th>
            <th>闸前→闸后</th>
            <th>新令 / 被挤令</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {events.length === 0 && (
            <tr>
              <td colSpan={7} className="淡">
                暂无闸口事件。
              </td>
            </tr>
          )}
          {events.map((e) => (
            <tr key={e.事件号}>
              <td className="淡">{e.时}</td>
              <td>
                <span
                  className={`徽章 ${
                    e.处置 === "拒" ? "拒" : e.处置 === "挤" ? "挤" : e.处置 === "入" ? "入" : "配"
                  }`}
                >
                  {e.处置}
                </span>
              </td>
              <td className={e.valid ? "好" : "坏"}>{String(e.valid)}</td>
              <td>{e.容量}</td>
              <td className="淡">
                {e.闸前积压} → {e.闸后积压}
              </td>
              <td className="淡" style={{ fontFamily: "var(--mono)", fontSize: "0.74rem" }}>
                {e.新令号 ? <令号 id={e.新令号} onPick={查令} /> : null}
                {e.被挤令号 ? (
                  <>
                    {" / 挤 "}
                    <令号 id={e.被挤令号} onPick={查令} />
                  </>
                ) : null}
              </td>
              <td className="淡" style={{ maxWidth: 360 }}>
                {e.说明}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
