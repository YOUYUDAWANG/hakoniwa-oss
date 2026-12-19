"use strict";
const $ = (id) => document.getElementById(id);
const node = (tag, text, cls) => {
  const n = document.createElement(tag);
  n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
const fmt = (n, digits = 2) => (n == null ? "无有效值" : n.toFixed(digits));
const hz = (n) => (n == null ? "未测得有效基频" : fmt(n) + " Hz");
const topText = (items) =>
  items.map((x) => x.label + " " + fmt(x.score, 3)).join(" · ");
function list(id, entries) {
  $(id).replaceChildren(
    ...entries.flatMap(([k, v]) => [node("dt", k), node("dd", v)]),
  );
}
function addRow(id, values) {
  const row = document.createElement("tr");
  row.append(...values.map((v) => node("td", v)));
  $(id).append(row);
}
function plot(id, values, envelope) {
  const canvas = $(id),
    ctx = canvas.getContext("2d");
  const w = canvas.width,
    h = canvas.height;
  ctx.clearRect(0, 0, w, h);
  ctx.strokeStyle = "#c8d5d2";
  ctx.beginPath();
  for (const y of [h / 4, h / 2, h * 0.75]) {
    ctx.moveTo(0, y);
    ctx.lineTo(w, y);
  }
  ctx.stroke();
  ctx.strokeStyle = "#245e68";
  ctx.lineWidth = 2;
  ctx.beginPath();
  values.forEach((v, i) => {
    const x = ((w - 2) * i) / (values.length - 1) + 1;
    if (envelope) {
      const top = ((1 - v[1]) * h) / 2,
        bottom = ((1 - v[0]) * h) / 2;
      ctx.moveTo(x, top);
      ctx.lineTo(x, Math.max(top + 1, bottom));
    } else {
      const y = Math.min(h - 1, (-v * h) / 120);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
  });
  ctx.stroke();
}
function mount(r) {
  const labels = [
    ...new Set([
      ...r.clips.map((c) => c.reference),
      ...Object.keys(r.esc10.mapping),
      "其他声音",
      "无法判定",
    ]),
  ];
  for (const c of r.clips)
    $("clip").add(
      new Option(c.reference + " · " + c.start_s + "–" + c.end_s + " s", c.id),
    );
  $("annotation").add(new Option("选择听辨结果", ""));
  for (const label of labels) $("annotation").add(new Option(label, label));
  let crop = null;
  const clip = () => crop || r.clips.find((c) => c.id === $("clip").value);
  const key = () =>
    [r.protocol, clip().source, clip().start_s, clip().sha256].join("/");
  const reviews = () => JSON.parse(localStorage.getItem(key()) || "[]");
  function render() {
    const c = clip(),
      q = c.quality;
    $("source").textContent =
      (c.source_kind || "程序合成") + " · " + c.source + " · 单声道 PCM";
    $("begin").textContent = c.start_s + " s";
    $("end").textContent = c.end_s + " s";
    $("player").src = c.audio || c.id + ".wav";
    plot("wave", c.wave, true);
    plot("spectrum", c.spectrum_db, false);
    $("quality").textContent =
      "16 kHz　峰值 " +
      fmt(q.peak, 3) +
      "　RMS " +
      (q.silent ? "−∞" : fmt(q.rms_dbfs, 1)) +
      " dBFS　满幅样点 " +
      fmt(100 * q.clipped_fraction) +
      "%";
    const outputs = [
      ["YAMNet v1", topText(c.yamnet.top) + "（未校准分数）", c.yamnet.ms],
      [
        "Praat",
        hz(c.praat.f0_median_hz) +
          " · 有声帧中位数，判有声 " +
          fmt(c.praat.voiced_fraction * 100, 0) +
          "%",
        c.praat.ms,
      ],
      [
        "eGeMAPSv02",
        hz(c.egemaps.f0_geomean_hz) + " · 有声段半音均值换算",
        c.egemaps.ms,
      ],
    ];
    $("outputs").replaceChildren(
      ...outputs.map(([name, value, ms]) => {
        const row = node("div", "", "output");
        row.append(
          node("strong", name),
          node("span", value),
          node("span", fmt(ms, 1) + " ms", "latency"),
        );
        return row;
      }),
    );
    list(
      "features",
      Object.entries(c.egemaps.features).map(([k, v]) => [k, fmt(v, 4)]),
    );
    $("truth").textContent =
      (c.source_kind?.startsWith("ESC")
        ? "数据集整段标签（子段可能不含该事件）"
        : "合成器参考") +
      " · " +
      c.reference +
      (c.reference_f0_hz ? "，基频 " + c.reference_f0_hz + " Hz" : "");
    $("annotation").value = "";
    try {
      const history = reviews(),
        last = history.at(-1);
      if (last) $("annotation").value = last.label;
      $("saved").textContent = last
        ? "本机复核 · " + last.label + " · 修订 " + history.length
        : "尚无人工复核";
    } catch {
      $("saved").textContent = "本机复核记录无法读取";
    }
  }
  $("clip").onchange = () => {
    crop = null;
    $("run-status").textContent = "";
    render();
  };
  if (document.querySelector("main").dataset.runner === "local") {
    const sources = [...r.clips, ...r.esc10.clips];
    const selector = $("input-source");
    sources.forEach((s) =>
      selector.add(new Option(s.reference + " · " + s.id, s.id)),
    );
    function bounds() {
      const s = sources[selector.selectedIndex];
      $("from").value = s.start_s;
      $("to").value = s.end_s;
      for (const input of [$("from"), $("to")]) {
        input.min = s.start_s;
        input.max = s.end_s;
      }
    }
    let attempts = 0,
      failures = 0;
    bounds();
    selector.onchange = bounds;
    $("recompute").hidden = false;
    $("recompute").onsubmit = async (ev) => {
      ev.preventDefault();
      attempts++;
      const button = ev.target.querySelector("button");
      button.disabled = true;
      $("run-status").textContent = "分析中…";
      try {
        const q = new URLSearchParams({
          source: selector.value,
          start: $("from").value,
          end: $("to").value,
        });
        const response = await fetch("segment?" + q);
        if (!response.ok) throw new Error(await response.text());
        crop = await response.json();

        $("clip").selectedIndex = -1;
        render();
        $("run-status").textContent =
          "已重算 · " + crop.start_s + "–" + crop.end_s + " s";
      } catch (err) {
        failures++;
        $("run-status").textContent = "分析失败 · " + err.message;
      } finally {
        button.disabled = false;
        $("run-status").textContent +=
          " · 本页异常 " + failures + "/" + attempts;
      }
    };
  }
  $("save").onclick = () => {
    const label = $("annotation").value;
    if (!label) {
      $("saved").textContent = "请先选择听辨标签";
      return;
    }
    try {
      const history = reviews();
      history.push({ label, at: new Date().toISOString() });
      localStorage.setItem(key(), JSON.stringify(history));
      render();
    } catch {
      $("saved").textContent = "保存失败，请检查浏览器存储权限";
    }
  };
  $("export").onclick = () => {
    const c = clip();
    let history;
    try {
      history = reviews();
    } catch {
      $("saved").textContent = "复核记录无法读取，导出已中止";
      return;
    }
    const out = {
      protocol: r.protocol,
      run_utc: c.analysis_utc || r.run_utc,
      source_sha256: c.source_sha256 || c.sha256,
      source: c.source,
      source_kind: c.source_kind || "synthetic",
      segment: [c.start_s, c.end_s],
      sha256: c.sha256,
      quality: c.quality,
      versions: r.versions,
      yamnet_sha256: r.yamnet_sha256,
      praat_engine: r.praat_engine,
      reference: c.reference,
      reference_f0_hz: c.reference_f0_hz,
      predictions: {
        yamnet: c.yamnet,
        praat: c.praat,
        egemaps_f0_hz: c.egemaps.f0_geomean_hz,
        egemaps_ms: c.egemaps.ms,
      },
      uncertainty:
        "YAMNet scores uncalibrated; F0 conditional on voicing and a single periodic source",
      human_revisions: history.map((h) => ({
        label: h.label,
        date_utc: h.at.slice(0, 10),
      })),
    };
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(out, null, 2)], { type: "application/json" }),
    );
    const a = document.createElement("a");
    a.href = url;
    a.download = "acoustic-" + c.id + ".json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const b = r.htad;
  $("htad-summary").textContent =
    "HTAD · " +
    b.groups +
    " 人，" +
    b.n +
    " 窗，" +
    b.labels.length +
    " 项活动。每折留出一整个人，三折等权。";
  for (const m of b.runs)
    addRow("htad", [
      m.model === "多数类" ? "多数类基线" : m.inputs + " / " + m.model,
      fmt(m.mean_fold_f1, 3),
      fmt(m.pooled_accuracy * 100, 1) + "%",
      m.folds.map((f) => fmt(f.macro_f1, 3)).join(" / "),
    ]);
  for (const sample of b.examples)
    $("window").add(new Option(sample.row, sample.row));
  function windowResult() {
    const example = b.examples[$("window").selectedIndex];
    $("window-ref").textContent = "数据集标签 · " + example.label;
    list("window-models", Object.entries(example.predictions));
  }
  $("window").onchange = windowResult;
  windowResult();
  const clips = r.esc10.clips;
  $("esc-summary").textContent =
    "ESC-10 · 四类各五段。首位命中 " +
    clips.filter((c) => c.top1_hit).length +
    "/" +
    clips.length +
    "，前三命中 " +
    clips.filter((c) => c.top3_hit).length +
    "/" +
    clips.length +
    "。";
  for (const c of clips) addRow("esc", [c.id, c.reference, topText(c.top)]);
  $("runtime").textContent =
    r.run_utc +
    " · " +
    r.platform +
    " · CPU · 峰值 RSS " +
    fmt(r.peak_rss_mib, 1) +
    " MiB · 总耗时 " +
    fmt(r.wall_including_io_ms / 1000, 2) +
    " s · 未完成波形 " + r.technical_failures +
    " · 合成样本缺失基频 " + r.invalid_praat_f0 + "/" + r.clips.length;
  list("versions", [
    ...Object.entries(r.versions),
    ["Python", r.python],
    ["Praat 内核", r.praat_engine],
    ["YAMNet v1 SHA-256", r.yamnet_sha256],
  ]);
  render();
  $("work").hidden = false;
  $("status").hidden = true;
}
(async () => {
  try {
    const response = await fetch("results.json");
    if (!response.ok) throw new Error("HTTP " + response.status);
    mount(await response.json());
  } catch (error) {
    $("status").textContent = "实验结果读取失败 · " + error.message;
  }
})();
