"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, text) => {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  return n;
};
const fragment = new URLSearchParams(location.hash.slice(1));
if (fragment.has("token")) {
  sessionStorage.setItem("ga-workbench-token", fragment.get("token"));
  history.replaceState(null, "", location.pathname + location.search);
}
let items = [],
  settings,
  data,
  selection = 0;
const labels = {
  legacy: "历史快照",
  basic: "请求",
  service: "服务",
  detail: "细粒度",
  off: "关闭",
};
const fmt = (n) =>
  Number.isFinite(n)
    ? n.toLocaleString("zh-CN", { maximumFractionDigits: 3 })
    : "—";
const ms = (n) => (Number.isFinite(n) ? fmt(n) + " ms" : "—");
const date = (s) =>
  s ? new Date(s * 1000).toLocaleString("zh-CN", { hour12: false }) : "—";
const bytes = (n) =>
  n >= 1048576 ? fmt(n / 1048576) + " MiB" : fmt(n / 1024) + " KiB";
function note(text) {
  return el("p", text);
}
async function api(path, body) {
  const r = await fetch("/api/selfhosted/" + path, {
    method: body ? "POST" : "GET",
    headers: {
      "X-GA-Token": sessionStorage.getItem("ga-workbench-token") || "",
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw Error((await r.json()).error || String(r.status));
  return r.json();
}
function table(target, title, heads, rows) {
  target.append(el("h2", title));
  if (!rows.length) {
    target.append(note("暂无观测值"));
    return;
  }
  const box = el("div");
  box.className = "scroll";
  const t = el("table"),
    h = t.createTHead().insertRow();
  for (const v of heads) h.append(el("th", v));
  const b = t.createTBody();
  for (const row of rows) {
    const tr = b.insertRow();
    for (const v of row) tr.append(el("td", v ?? "—"));
  }
  box.append(t);
  target.append(box);
}
function levels() {
  $("levels").replaceChildren();
  $("default-level").textContent = "· " + labels[settings.level];
  for (const l of settings.levels) {
    const label = el("label"),
      input = el("input");
    input.type = "radio";
    input.name = "level";
    input.value = l.id;
    input.checked = l.id === settings.level;
    label.append(
      input,
      el("b", l.name),
      el("small", l.impact),
      el("small", l.storage),
    );
    $("levels").append(label);
  }
}
function catalog() {
  parent.postMessage(
    { type: "infra-runs", items, id: data?.id || "" },
    location.origin,
  );
}
window.addEventListener("message", (event) => {
  if (
    event.origin === location.origin &&
    event.source === parent &&
    event.data?.type === "infra-select" &&
    items.some((r) => r.id === event.data.id)
  )
    openRun(event.data.id);
});
async function openRun(id) {
  const version = ++selection;
  $("status").textContent = "正在读取运行记录…";
  try {
    const value = await api("runs/" + encodeURIComponent(id));
    if (selection !== version) return;
    data = value;
    history.replaceState(null, "", "?run=" + encodeURIComponent(id));
    catalog();
    render();
    $("status").textContent = "";
  } catch (e) {
    if (selection === version) $("status").textContent = e.message;
  }
}
function metric(title, value) {
  const d = el("div");
  d.className = "metric";
  d.append(el("small", title), el("b", value));
  return d;
}
function render() {
  $("report").hidden = false;
  $("title").textContent =
    items.find((r) => r.id === data.id)?.title || data.model || data.id;
  $("identity").textContent = [
    data.model,
    data.host,
    data.cards ? "卡 " + data.cards.join("、") : "",
    date(data.started_at),
    labels[data.level],
    data.id,
  ]
    .filter(Boolean)
    .join(" · ");
  $("summary").replaceChildren(
    metric(
      "任务墙钟",
      Number.isFinite(data.result.elapsed_s)
        ? fmt(data.result.elapsed_s) + " s"
        : "—",
    ),
    metric(
      "完成步骤 / 请求记录",
      data.observed_steps.filter((r) => r.end).length +
        " / " +
        data.requests.length,
    ),
    metric(
      "最慢模型调用",
      ms(Math.max(...data.requests.map((r) => r.marks?.end ?? -Infinity))),
    ),
    metric("服务快照", data.samples),
  );
  const link = $("dsh-link");
  link.hidden = !data.session;
  if (data.session)
    link.href = "/?tab=timing&key=" + encodeURIComponent("dsh/" + data.session);
  const pick = $("request");
  pick.replaceChildren();
  data.requests.forEach((r, i) => {
    const o = el(
      "option",
      "#" + (i + 1) + " · " + (r.purpose || "agent") + " · " + ms(r.marks?.end),
    );
    o.value = i;
    pick.append(o);
  });
  pick.disabled = !data.requests.length;
  rawGrid.reset(data);
  overview();
  showRequest();
  metrics();
  requests();
}
function overview() {
  const target = $("overview");
  target.replaceChildren();
  const rows = data.observed_steps;
  if (!rows.length && !data.requests.length) return;
  const first = Math.min(
      rows[0]?.start ?? Infinity,
      ...data.requests.map((r) => r.ts),
    ),
    last = Math.max(
      ...rows.map((r) => r.end ?? r.message ?? r.start),
      ...data.requests.map((r) => r.ts + (r.marks?.end || 0)),
    ),
    range = Math.max(1, last - first);
  target.append(el("h2", "整次运行 · DSH 原生事件"));
  for (const [name, items] of [
    [
      "模型调用",
      data.requests.map((r, i) => [
        r.ts,
        r.ts + (r.marks?.end || 0),
        "请求 #" + (i + 1),
        i,
      ]),
    ],
    [
      "模型步骤",
      rows
        .filter((r) => r.message)
        .map((r) => [r.start, r.message, "步骤 " + r.step]),
    ],
    [
      "工具调用",
      rows.flatMap((r) =>
        r.tools.filter((t) => t.end).map((t) => [t.start, t.end, t.name]),
      ),
    ],
  ]) {
    const row = el("div"),
      track = el("div");
    row.className = "lane";
    track.className = "track";
    for (const [start, end, label, requestIndex] of items) {
      const b = el(requestIndex === undefined ? "span" : "button");
      b.className = "bar";
      if (requestIndex !== undefined) {
        b.dataset.request = requestIndex;
        b.setAttribute("aria-label", label);
        b.onclick = () => {
          $("request").value = requestIndex;
          showRequest();
        };
      }
      b.style.left = (100 * (start - first)) / range + "%";
      b.style.width = (100 * (end - start)) / range + "%";
      b.title = label + " · " + ms(end - start);
      track.append(b);
    }
    row.append(el("span", name), track, el("span", items.length + " 段"));
    target.append(row);
  }
  const ticks = el("div");
  ticks.className = "time-ticks";
  for (const fraction of [0, 0.25, 0.5, 0.75, 1])
    ticks.append(el("span", Math.round((range * fraction) / 1000) + " s"));
  target.append(ticks);
  target.append(
    note(
      "横轴 0 至 " +
        fmt(range / 1000) +
        " s。模型步骤包含准备、重试和模型返回；工具区间取自调用与回执。",
    ),
  );
}
function lanes(target, title, rows, extent) {
  target.append(el("h2", title));
  const axis = el("div");
  axis.className = "axis";
  axis.append(el("span", "0 ms"), el("span", ms(extent)));
  target.append(axis);
  for (const [label, start, end] of rows) {
    if (!Number.isFinite(start) || !Number.isFinite(end) || end < start)
      continue;
    const lane = el("div"),
      track = el("div"),
      bar = el("div");
    lane.className = "lane";
    track.className = "track";
    bar.className = "bar";
    bar.style.left = (100 * start) / Math.max(extent, 1) + "%";
    bar.style.width = (100 * (end - start)) / Math.max(extent, 1) + "%";
    bar.title = ms(start) + " → " + ms(end);
    track.append(bar);
    lane.append(el("span", label), track, el("span", ms(end - start)));
    target.append(lane);
  }
}
const latencyNames = {
  e2e: "端到端",
  time_in_queue: "排队",
  time_to_first_token: "服务 TTFT",
  time_in_model_prefill: "Prefill",
  time_in_model_decode: "Decode",
  time_in_model_inference: "引擎推理",
  time_in_scheduler: "调度器",
  time_in_model_forward: "模型前向",
  time_in_model_execute: "模型执行",
};
function showRequest() {
  for (const bar of $("overview").querySelectorAll("[data-request]"))
    bar.setAttribute(
      "aria-pressed",
      String(bar.dataset.request === $("request").value),
    );
  const c = $("client"),
    s = $("server");
  c.replaceChildren();
  s.replaceChildren();
  s.className = "server";
  const r = data.requests[Number($("request").value)];
  if (!r) {
    c.append(
      note("这次运行没有请求级打点。已有服务快照可在「服务统计」查看。"),
    );
    return;
  }
  if (!r.marks) {
    c.append(note("已记录请求开始，尚未收到结束边界。"));
    return;
  }
  const m = r.marks,
    rows = [
      ["DSH 模型调用", 0, m.end],
      ["请求与凭据准备", 0, m.context_start],
      ["上下文与图片转换", m.context_start, m.context_end],
      ["模型参数组装", m.context_end, m.provider_start],
    ];
  for (const [i, a] of (r.attempts || []).entries()) {
    const name = "HTTP " + (i + 1) + " · ";
    rows.push(
      [name + "等待响应头", a.send, a.headers ?? a.failed],
      [name + "请求体发完", a.send, a.body_sent],
      [name + "发完至响应头", a.body_sent, a.headers],
      [name + "接收响应体", a.headers, a.body_end],
    );
  }
  const a = r.attempts?.at(-1);
  rows.push(
    ["响应头至首个输出", a?.headers, m.first_output],
    ["输出块接收", m.first_output, m.last_output],
    ["客户端收尾", m.last_output, m.end],
  );
  lanes(c, "客户端泳道 · 相对本次调用开始", rows, m.end);
  c.append(
    note(
      "状态 " +
        r.status +
        " · 首个有效输出 " +
        ms(m.first_output) +
        " · " +
        fmt(r.chunks) +
        " 个非空输出块。父子区间可能重叠。",
    ),
  );
  const ids = new Set((r.attempts || []).map((a) => a.trace_id)),
    spans = data.traces.filter((v) => ids.has(v.trace_id));
  engineDetail(s, ids);
  if (!spans.length) {
    s.append(
      note("服务端请求追踪未关联。服务统计保留该实例在采样窗口内的观测。"),
    );
    return;
  }
  const first = Math.min(...spans.map((v) => v.start_ms)),
    end = Math.max(...spans.map((v) => v.end_ms));
  lanes(
    s,
    "服务端泳道 · 服务端时钟，相对最早 span",
    spans.map((v) => [v.name, v.start_ms - first, v.end_ms - first]),
    end - first,
  );
  const values = spans.flatMap((v) =>
    Object.entries(v.attrs).map(([k, n]) => [
      v.name,
      latencyNames[k.split(".").at(-1)] || k,
      k.startsWith("gen_ai.latency.") ? ms(n * 1000) : fmt(n),
    ]),
  );
  table(s, "服务端请求分解", ["span", "指标", "观测值"], values);
}
function engineDetail(target, ids) {
  for (const trace of ids) {
    const outputs = data.engine
      .filter((e) => e.trace_id === trace)
      .sort((a, b) => a.ts - b.ts);
    if (!outputs.length) continue;
    const ev = outputs.flatMap((o) => o.events),
      tokens = outputs.filter((o) => o.tokens > 0),
      first = tokens[0]?.ts,
      last = tokens.at(-1)?.ts;
    const origin = Math.min(outputs[0].ts, ...ev.map((e) => e[1])),
      bars = [];
    for (let i = 0; i < ev.length; i++) {
      const [what, ts] = ev[i];
      const next = ev[i + 1]?.[1] ?? first;
      if (next >= ts)
        bars.push([what, (ts - origin) * 1000, (next - origin) * 1000]);
    }
    if (first != null)
      bars.push([
        "首批至末批输出",
        (first - origin) * 1000,
        (last - origin) * 1000,
      ]);
    lanes(
      target,
      "引擎泳道 · engine core 单调时钟",
      bars,
      (outputs.at(-1).ts - origin) * 1000,
    );
    const gaps = tokens
      .slice(1)
      .map((o, i) => (o.ts - tokens[i].ts) * 1000)
      .sort((a, b) => a - b);
    target.append(
      note(
        "引擎输出 " +
          tokens.length +
          " 批，共 " +
          fmt(tokens.reduce((n, o) => n + o.tokens, 0)) +
          " token；批间隔 P50 " +
          ms(quant(gaps, 0.5)) +
          "，P95 " +
          ms(quant(gaps, 0.95)) +
          "。一次迭代可返回多个 token。",
      ),
    );
    table(
      target,
      "引擎调度与输出",
      [
        "相对时间",
        "返回 token 数",
        "事件",
        "Prefill / KV 计数",
        "插件累计丢样",
      ],
      outputs.map((o) => [
        ms((o.ts - origin) * 1000),
        o.tokens,
        o.events.map((e) => e[0]).join("、"),
        Object.entries(o.prefill)
          .map(([k, v]) => k + "=" + v)
          .join(", "),
        o.dropped_total,
      ]),
    );
  }
}
function quant(arr, p) {
  if (!arr.length) return null;
  return arr[Math.ceil(arr.length * p) - 1];
}
function requests() {
  const summary = $("request-stats"),
    details = $("request-table");
  summary.replaceChildren();
  details.replaceChildren();
  if (data.observed_steps.length)
    table(
      details,
      "DSH 原生步骤",
      [
        "步骤",
        "模型步骤",
        "首个已识别输出",
        "工具调用",
        "输入 token",
        "输出 token",
        "已记录额外尝试",
      ],
      data.observed_steps.map((r) => [
        r.step,
        ms(r.message - r.start),
        ms(r.first_output - r.start),
        r.tools.map((t) => t.name + " " + ms(t.end - t.start)).join("、"),
        fmt(r.usage?.inputTokens),
        fmt(r.usage?.outputTokens),
        r.retry,
      ]),
    );
  const series = [
    ["模型调用", (r) => r.marks?.end],
    ["上下文转换", (r) => r.marks?.context_end - r.marks?.context_start],
    ["客户端首个输出", (r) => r.marks?.first_output],
    [
      "HTTP 等待响应头",
      (r) => r.attempts?.at(-1)?.headers - r.attempts?.at(-1)?.send,
    ],
  ];
  const stats = series.map(([n, f]) => [
    n,
    data.requests.map(f).filter(Number.isFinite),
  ]);
  stats.push([
    "客户端输出块间隔",
    data.requests.flatMap((r) => r.output_intervals_ms || []),
  ]);
  table(
    summary,
    "客户端耗时分布",
    ["阶段", "样本数", "均值", "P50", "P95", "最大"],
    stats.map(([n, a]) => {
      a.sort((x, y) => x - y);
      return [
        n,
        a.length,
        ms(a.reduce((s, v) => s + v, 0) / a.length),
        ms(quant(a, 0.5)),
        ms(quant(a, 0.95)),
        ms(a.at(-1)),
      ];
    }),
  );
  table(
    details,
    "模型调用明细",
    [
      "序号",
      "状态",
      "耗时",
      "首个输出",
      "输入 token",
      "缓存读取 token",
      "输出 token",
      "HTTP 尝试",
    ],
    data.requests.map((r, i) => [
      i + 1,
      r.status || "仅开始",
      ms(r.marks?.end),
      ms(r.marks?.first_output),
      fmt(r.usage?.inputTokens),
      fmt(r.usage?.cacheReadTokens),
      fmt(r.usage?.outputTokens),
      r.attempts?.length || "—",
    ]),
  );
}
function metrics() {
  const v = data.service,
    t = $("metrics-tables");
  t.replaceChildren();
  const filter = $("metric-filter").value.toLowerCase();
  const phaseNames = {
    request_queue_time_seconds: "请求排队",
    request_prefill_time_seconds: "Prefill 预填充",
    request_decode_time_seconds: "Decode 解码",
    request_inference_time_seconds: "引擎推理",
    time_to_first_token_seconds: "服务首 token",
    inter_token_latency_seconds: "引擎 token 间隔",
    request_time_per_output_token_seconds: "每请求平均输出 token 间隔",
    e2e_request_latency_seconds: "端到端",
  };
  const phase = (r) => phaseNames[r.name.replace(/^vllm:/, "")];
  const match = (r) =>
    (r.name + " " + r.labels + " " + (phase(r) || ""))
      .toLowerCase()
      .includes(filter);
  $("scope").textContent =
    "范围为整个推理实例，包含同一时段的并发请求。" +
    v.intervals +
    " 个有效快照区间，" +
    (data.sample_errors + v.errors) +
    " 次采集或读取失败，" +
    v.resets +
    " 个重启或计数回退标记。分位数取直方图桶上界；无有限上界时显示 —。";
  if (data.level === "legacy" && data.samples === 2)
    $("scope").textContent +=
      " 历史记录只有起止两个观测点，运行中的瞬时峰值未知。";
  const trends = $("trends");
  trends.replaceChildren();
  trends.className = "trend";
  const keys = [...new Set(v.trend.flatMap((p) => Object.keys(p.values)))];
  for (const k of keys) {
    const pts = v.trend.filter((p) => Number.isFinite(p.values[k]));
    if (pts.length < 2) continue;
    const vals = pts.map((p) => p.values[k]),
      hi = Math.max(...vals),
      lo = Math.min(...vals);
    const box = el("div"),
      svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"),
      line = document.createElementNS(svg.namespaceURI, "polyline");
    svg.setAttribute("viewBox", "0 0 200 42");
    svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("class", "spark");
    const duration = Math.max(1, pts.at(-1).ts - pts[0].ts);
    line.setAttribute(
      "points",
      pts
        .map(
          (p) =>
            (200 * (p.ts - pts[0].ts)) / duration +
            "," +
            (39 - (36 * (p.values[k] - lo)) / (hi - lo || 1)),
        )
        .join(" "),
    );
    line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#337963");
    if (data.level !== "legacy") svg.append(line);
    else
      for (const p of pts) {
        const dot = document.createElementNS(svg.namespaceURI, "circle");
        dot.setAttribute("cx", 2 + (196 * (p.ts - pts[0].ts)) / duration);
        dot.setAttribute("cy", 39 - (36 * (p.values[k] - lo)) / (hi - lo || 1));
        dot.setAttribute("r", 2);
        dot.setAttribute("fill", "#337963");
        svg.append(dot);
      }
    box.append(
      el("small", k.split(" ")[0] + " · " + fmt(lo) + " 至 " + fmt(hi)),
      svg,
    );
    box.title = k;
    trends.append(box);
  }
  if (!filter) {
    const get = (name) =>
      v.counters
        .filter((x) => x.name === "vllm:" + name)
        .reduce((n, x) => n + x.delta, 0);
    const indicators = [
      [
        "前缀 KV 命中率",
        "prefix_cache_hits_total",
        "prefix_cache_queries_total",
      ],
      ["多模态缓存命中率", "mm_cache_hits_total", "mm_cache_queries_total"],
      [
        "推测 token 接受率",
        "spec_decode_num_accepted_tokens_total",
        "spec_decode_num_draft_tokens_total",
      ],
    ];
    const d = el("div");
    d.className = "summary";
    for (const [label, n, den] of indicators) {
      const total = get(den);
      const exists = v.counters.some((x) => x.name === "vllm:" + n);
      d.append(
        metric(
          label,
          total && exists ? fmt((100 * get(n)) / total) + "%" : "—",
        ),
      );
    }
    t.append(d);
  }
  const hist = v.hist
    .filter(match)
    .sort(
      (a, b) =>
        Number(/seconds$/.test(b.name)) - Number(/seconds$/.test(a.name)),
    );
  table(
    t,
    "服务阶段耗时",
    ["阶段", "实例标签", "样本数", "均值", "P50 上界", "P95 上界", "P99 上界"],
    hist
      .filter(phase)
      .map((r) => [
        phase(r),
        r.labels,
        fmt(r.n),
        ...[r.mean, r.p50, r.p95, r.p99].map((n) =>
          ms(n == null ? null : n * 1000),
        ),
      ]),
  );
  table(
    t,
    "分布与耗时",
    ["指标", "实例标签", "样本数", "均值", "P50 上界", "P95 上界", "P99 上界"],
    hist.map((r) => {
      const f = (n) =>
        r.name.endsWith("_seconds") ? ms(n == null ? null : n * 1000) : fmt(n);
      return [
        r.name,
        r.labels,
        fmt(r.n),
        f(r.mean),
        f(r.p50),
        f(r.p95),
        f(r.p99),
      ];
    }),
  );
  table(
    t,
    "累计计数的窗口增量",
    ["指标", "实例标签", "增量"],
    v.counters.filter(match).map((r) => [r.name, r.labels, fmt(r.delta)]),
  );
  table(
    t,
    "瞬时指标",
    ["指标", "实例标签", "最小", "最大", "最近"],
    v.gauges
      .filter(match)
      .map((r) => [r.name, r.labels, fmt(r.min), fmt(r.max), fmt(r.last)]),
  );
  const dev = data.devices;
  if (dev) {
    table(
      t,
      "设备 exporter · 瞬时指标",
      ["指标", "设备标签", "最小", "最大", "最近"],
      dev.gauges
        .filter(match)
        .map((r) => [r.name, r.labels, fmt(r.min), fmt(r.max), fmt(r.last)]),
    );
    table(
      t,
      "设备 exporter · 计数增量",
      ["指标", "设备标签", "增量"],
      dev.counters.filter(match).map((r) => [r.name, r.labels, fmt(r.delta)]),
    );
  } else
    t.append(
      note(
        "设备 exporter 无采样。细粒度档可通过已转发的设备指标端点采集 NPU 数据。",
      ),
    );
}
async function load() {
  try {
    [items, settings] = await Promise.all([api("runs"), api("settings")]);
    levels();
    catalog();
    const id = new URLSearchParams(location.search).get("run");
    if (items.length)
      await openRun(items.find((r) => r.id === id)?.id || items[0].id);
    else {
      $("status").textContent = "暂无自部署 DSH 运行记录。";
      $("setup").open = true;
    }
  } catch (e) {
    $("status").textContent = e.message;
  }
}
$("save").onclick = async () => {
  try {
    settings = await api("settings", {
      level: document.querySelector("input[name=level]:checked").value,
    });
    levels();
    $("saved").textContent = "已保存";
  } catch (e) {
    $("saved").textContent = e.message;
  }
};

$("reload").onclick = load;
$("request").onchange = showRequest;
$("metric-filter").oninput = metrics;
document.querySelectorAll("[data-tab]").forEach(
  (b) =>
    (b.onclick = () => {
      if (b.dataset.tab === "raw") void rawGrid.open();
      for (const x of document.querySelectorAll("[data-tab]")) {
        const on = x === b;
        x.setAttribute("aria-selected", on);
        $(x.dataset.tab).hidden = !on;
      }
    }),
);
$("export").onclick = () => {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
  );
  const a = el("a");
  a.href = url;
  a.download = data.id + ".json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
if (parent === window) {
  const url = new URL("/", location.href);
  url.searchParams.set("tab", "infra");
  const run = new URLSearchParams(location.search).get("run");
  if (run) url.searchParams.set("run", run);
  location.replace(url);
} else load();
