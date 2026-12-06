const rawGrid = (() => {
  let sheets,
    run,
    loading,
    version = 0,
    column = -1,
    direction = 1,
    page = 0,
    visible = [];
  const size = 60;
  const get = (id) => document.getElementById(id);
  function reset(data) {
    version++;
    run = data.id;
    sheets = null;
    loading = null;
    visible = [];
    get("raw-grid").replaceChildren();
    get("dataset").replaceChildren();
    get("page-info").textContent = "";
    get("filter-raw").value = "";
    get("csv").disabled = true;
    if (!get("raw").hidden) void open();
  }
  async function open() {
    if (sheets || loading) return;
    const current = version;
    get("raw-note").textContent = "读取原始观测…";
    loading = api("runs/" + encodeURIComponent(run) + "/tables");
    try {
      const result = await loading;
      if (current !== version) return;
      sheets = result;
      for (const key of Object.keys(result)) {
        const option = new Option(key + " · " + (result[key].length - 1), key);
        get("dataset").add(option);
      }
      get("dataset").value = "推理请求";
      change();
    } catch (e) {
      if (current === version) get("raw-note").textContent = e.message;
    } finally {
      if (current === version) loading = null;
    }
  }
  function change() {
    column = -1;
    direction = 1;
    page = 0;
    draw();
  }
  function draw() {
    if (!sheets) return;
    const [heads, ...rows] = sheets[get("dataset").value];
    const q = get("filter-raw").value.trim().toLowerCase();
    visible = q
      ? rows.filter((row) =>
          row.some((v) => v != null && String(v).toLowerCase().includes(q)),
        )
      : rows;
    if (column >= 0)
      visible.sort((a, b) => {
        const x = a[column],
          y = b[column];
        if (x == null || y == null)
          return Number(x == null) - Number(y == null);
        return (
          direction *
          (typeof x === "number" && typeof y === "number"
            ? x - y
            : String(x).localeCompare(String(y), "zh-CN", { numeric: true }))
        );
      });
    const table = document.createElement("table"),
      head = table.createTHead().insertRow();
    heads.forEach((h, i) => {
      const th = document.createElement("th"),
        btn = document.createElement("button");
      btn.textContent =
        h + (column === i ? (direction === 1 ? " ↑" : " ↓") : "");
      btn.onclick = () => {
        direction = column === i ? -direction : 1;
        column = i;
        page = 0;
        draw();
      };
      th.setAttribute(
        "aria-sort",
        column === i ? (direction === 1 ? "ascending" : "descending") : "none",
      );
      th.append(btn);
      head.append(th);
    });
    const body = table.createTBody();
    for (const row of visible.slice(page * size, (page + 1) * size)) {
      const tr = body.insertRow();
      for (const value of row) {
        const td = tr.insertCell();
        td.textContent =
          typeof value === "number"
            ? new Intl.NumberFormat("zh-CN", {
                maximumFractionDigits: 3,
                useGrouping: false,
              }).format(value)
            : (value ?? "—");
        td.title = String(value ?? "");
      }
    }
    get("raw-grid").replaceChildren(table);
    get("raw-note").textContent = visible.length
      ? "点击列名排序。空值表示该字段未记录。"
      : "当前筛选没有数据。";
    get("prev-page").disabled = page === 0;
    get("next-page").disabled = (page + 1) * size >= visible.length;
    get("csv").disabled = !visible.length;
    get("page-info").textContent = visible.length
      ? page * size +
        1 +
        "–" +
        Math.min((page + 1) * size, visible.length) +
        " / " +
        visible.length
      : "0 行";
  }
  function download(blob, name) {
    const url = URL.createObjectURL(blob),
      a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  get("dataset").onchange = () => {
    get("filter-raw").value = "";
    change();
  };
  get("filter-raw").oninput = () => {
    page = 0;
    draw();
  };
  get("prev-page").onclick = () => {
    page--;
    draw();
  };
  get("next-page").onclick = () => {
    page++;
    draw();
  };
  get("csv").onclick = () => {
    const name = get("dataset").value;
    function cell(v) {
      let s = String(v ?? "");
      if (typeof v === "string" && /^[=+@\-\t\r]/.test(s)) s = "'" + s;
      return '"' + s.replaceAll('"', '""') + '"';
    }
    download(
      new Blob(
        [
          "\uFEFF",
          [sheets[name][0], ...visible]
            .map((r) => r.map(cell).join(","))
            .join("\r\n"),
        ],
        { type: "text/csv;charset=utf-8" },
      ),
      run + "-" + name + ".csv",
    );
  };
  get("xlsx").onclick = async () => {
    const id = run,
      button = get("xlsx");
    button.disabled = true;
    button.textContent = "生成中…";
    try {
      const r = await fetch(
        "/api/selfhosted/runs/" + encodeURIComponent(id) + "/xlsx",
        {
          headers: {
            "X-GA-Token": sessionStorage.getItem("ga-workbench-token") || "",
          },
        },
      );
      if (!r.ok) throw Error("工作簿导出失败：" + r.status);
      download(await r.blob(), id + "-推理耗时.xlsx");
    } catch (e) {
      get("raw-note").textContent = e.message;
    } finally {
      button.disabled = false;
      button.textContent = "下载完整 Excel";
    }
  };
  return { open, reset };
})();
