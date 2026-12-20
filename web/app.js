const SERVICE_UUID = "0000fe95-0000-1000-8000-00805f9b34fb";
const DRAFT_KEY = "mijia_label_studio_web_draft_v1";
const LAST_DEVICE_KEY = "mijia_label_studio_web_last_device_v1";
const TEMPLATES_KEY = "mijia_label_studio_web_templates_v1";

const DEFAULT_QUICK_TEMPLATES = [
  {
    id: "builtin-mijia",
    name: "米家标签",
    spec: {
      length_mm: 40,
      margin_dots: 6,
      vertical: false,
      text_blocks: [
        { kind: "text", text: "米家标签\n让收纳更有序", x_dots: 6, y_dots: 6, width_dots: 308, height_dots: 84, font_px: 32, bold: true, align: "center", valign: "center", autofit: true },
      ],
    },
  },
  {
    id: "builtin-box",
    name: "收纳盒",
    spec: {
      length_mm: 45,
      margin_dots: 6,
      vertical: false,
      text_blocks: [
        { kind: "text", text: "收纳箱 #01\n充电线 / 适配器", x_dots: 6, y_dots: 6, width_dots: 348, height_dots: 84, font_px: 32, bold: true, align: "center", valign: "center", autofit: true },
      ],
    },
  },
  {
    id: "builtin-cable",
    name: "线缆标签",
    spec: {
      length_mm: 35,
      margin_dots: 6,
      vertical: false,
      text_blocks: [
        { kind: "text", text: "路由器电源 12V", x_dots: 6, y_dots: 6, width_dots: 268, height_dots: 84, font_px: 32, bold: true, align: "center", valign: "center", autofit: true },
      ],
    },
  },
];

let quickTemplates = [];
let managingTemplates = false;

// Compact CJK fallback fonts on jsDelivr (TTF/OTF supported by Pillow FreeType).
const DEFAULT_FONT_URLS = [
  "https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
  "https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
];

let pyodide = null;
let bridge = null;
let lastRender = null;
let bleConnected = false;
let bleBusy = false;
let savedBleDevice = null;
let previewImg = null;
let dragState = null;

function normalizeBlock(raw = {}) {
  return {
    kind: raw.kind || "text",
    text: raw.text ?? "新文字",
    qr_data: raw.qr_data ?? "https://mi.com",
    image_path: raw.image_path ?? "",
    image_name: raw.image_name ?? "",
    image_data: raw.image_data ?? "",
    threshold: raw.threshold ?? 160,
    dither: Boolean(raw.dither),
    x_dots: raw.x_dots ?? 6,
    y_dots: raw.y_dots ?? 6,
    width_dots: raw.width_dots ?? 120,
    height_dots: raw.height_dots ?? 84,
    font_family: raw.font_family || "微软雅黑",
    font_px: raw.font_px ?? 24,
    bold: raw.bold ?? true,
    align: raw.align || "center",
    autofit: raw.autofit ?? true,
    valign: raw.valign || "center",
  };
}

const state = {
  length_mm: 40,
  margin_dots: 6,
  active_block: 0,
  text_blocks: [
    normalizeBlock({
      kind: "text",
      text: "米家标签\n让收纳更有序",
      x_dots: 6,
      y_dots: 6,
      width_dots: 308,
      height_dots: 84,
      font_px: 32,
    }),
  ],
  smooth: true,
  vertical: false,
};

const $ = (id) => document.getElementById(id);
const canvas = $("previewCanvas");
const ctx = canvas.getContext("2d");

function setNotice(msg, isError = false) {
  const el = $("noticeBar");
  el.textContent = msg;
  el.classList.toggle("error", isError);
}

function setPill(id, text, cls = "") {
  const el = $(id);
  el.textContent = text;
  el.className = "pill" + (cls ? ` ${cls}` : "");
}

function dataUrlToBytes(dataUrl) {
  const b64 = dataUrl.includes(",") ? dataUrl.split(",")[1] : dataUrl;
  const binary = atob(b64);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i);
  return out;
}

function createCompactImageDataUrl(file, maxEdge = 384) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      try {
        URL.revokeObjectURL(url);
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        if (w > maxEdge || h > maxEdge) {
          const ratio = Math.min(maxEdge / w, maxEdge / h);
          w = Math.max(1, Math.round(w * ratio));
          h = Math.max(1, Math.round(h * ratio));
        }
        const off = document.createElement("canvas");
        off.width = w;
        off.height = h;
        const octx = off.getContext("2d");
        octx.drawImage(img, 0, 0, w, h);
        resolve(off.toDataURL("image/png"));
      } catch (err) {
        reject(err);
      }
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("图片解码失败"));
    };
    img.src = url;
  });
}

function hydrateBlockImages() {
  if (!bridge) return;
  state.text_blocks.forEach((b, idx) => {
    if ((b.kind || "text") !== "image" || !b.image_data) return;
    try {
      const bytes = dataUrlToBytes(b.image_data);
      const fname = (b.image_name || `embedded_${idx}.png`).replace(/\.[^.]+$/, ".png");
      b.image_path = bridge.register_image(`blk_${idx}_${fname}`, bytes);
    } catch (_) {
      b.image_path = "";
    }
  });
}

function saveDraft() {
  try {
    const copy = {
      ...state,
      text_blocks: state.text_blocks.map((b) => ({
        ...b,
        image_path: "",
      })),
    };
    localStorage.setItem(DRAFT_KEY, JSON.stringify(copy));
  } catch (_) {}
}

function migrateLegacySpecToBlocks(sp, rawData = null) {
  const m = sp.margin_dots ?? state.margin_dots;
  const len = (sp.length_mm || state.length_mm) * 8;
  const maxW = sp.vertical ? 96 : len;
  const maxH = sp.vertical ? len : 96;
  const legacyImageData =
    rawData && typeof rawData.image_png === "string" && rawData.image_png
      ? `data:image/png;base64,${rawData.image_png}`
      : "";
  if (sp.mode === "qr") {
    const qrSize = Math.max(24, Math.min(maxW - 2 * m, maxH - 2 * m));
    const blocks = [
      normalizeBlock({
        kind: "qr",
        qr_data: sp.qr_data || "https://mi.com",
        x_dots: m,
        y_dots: m,
        width_dots: qrSize,
        height_dots: qrSize,
      }),
    ];
    if (sp.qr_caption) {
      blocks.push(
        normalizeBlock({
          kind: "text",
          text: sp.qr_caption,
          x_dots: sp.vertical ? m : Math.min(m + qrSize + 4, maxW - 16),
          y_dots: sp.vertical ? Math.min(m + qrSize + 4, maxH - 16) : m,
          width_dots: sp.vertical ? maxW - 2 * m : Math.max(16, maxW - 2 * m - qrSize - 4),
          height_dots: sp.vertical ? Math.max(16, maxH - 2 * m - qrSize - 4) : maxH - 2 * m,
          font_family: sp.font_family || "微软雅黑",
          font_px: sp.font_px || 24,
          bold: sp.bold ?? true,
          align: sp.align || "center",
          autofit: sp.autofit ?? true,
        })
      );
    }
    return blocks;
  }
  if (sp.mode === "image") {
    return [
      normalizeBlock({
        kind: "image",
        image_data: legacyImageData,
        image_name: legacyImageData ? "模板图片.png" : "",
        threshold: sp.threshold ?? 160,
        dither: Boolean(sp.dither),
        x_dots: m,
        y_dots: m,
        width_dots: maxW - 2 * m,
        height_dots: maxH - 2 * m,
      }),
    ];
  }
  if (Array.isArray(sp.text_blocks) && sp.text_blocks.length > 0) {
    const blockImages = rawData && typeof rawData.block_images === "object" ? rawData.block_images : null;
    return sp.text_blocks.map((blk, idx) => {
      let imageData = blk.image_data || "";
      if (!imageData && blockImages && typeof blockImages[String(idx)] === "string") {
        imageData = `data:image/png;base64,${blockImages[String(idx)]}`;
      }
      return normalizeBlock({
        ...blk,
        image_path: "",
        image_data: imageData,
        image_name: blk.image_name || (imageData ? `模板图片_${idx + 1}.png` : ""),
      });
    });
  }
  return [
    normalizeBlock({
      kind: "text",
      text: sp.text || "",
      x_dots: m,
      y_dots: m,
      width_dots: maxW - 2 * m,
      height_dots: maxH - 2 * m,
      font_family: sp.font_family || "微软雅黑",
      font_px: sp.font_px || 32,
      bold: sp.bold ?? true,
      align: sp.align || "center",
      autofit: sp.autofit ?? true,
    }),
  ];
}

function saveQuickTemplates() {
  try {
    localStorage.setItem(TEMPLATES_KEY, JSON.stringify(quickTemplates));
  } catch (_) {}
}

function loadQuickTemplates() {
  try {
    const raw = localStorage.getItem(TEMPLATES_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        quickTemplates = parsed;
        return;
      }
    }
  } catch (_) {}
  quickTemplates = DEFAULT_QUICK_TEMPLATES.map((t) => JSON.parse(JSON.stringify(t)));
}

async function applyTemplateSpec(sp, rawData = null) {
  state.length_mm = sp.length_mm || 40;
  state.margin_dots = sp.margin_dots ?? 6;
  state.vertical = Boolean(sp.vertical);
  state.text_blocks = migrateLegacySpecToBlocks(sp, rawData);
  state.active_block = 0;
  clampBlocks();
  hydrateBlockImages();
  syncUiFromState();
  await restoreMissingLocalFonts();
  syncUiFromState();
  scheduleRender(true);
}

function addQuickTemplate(name, spec) {
  const cleanName = (name || "").trim() || "自定义模板";
  const cleanSpec = {
    ...spec,
    text_blocks: (spec.text_blocks || []).map((b) => ({ ...b, image_path: "" })),
  };
  const existingIdx = quickTemplates.findIndex((t) => t.name === cleanName);
  const entry = {
    id: `tpl-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    name: cleanName,
    spec: cleanSpec,
  };
  if (existingIdx >= 0) {
    quickTemplates[existingIdx] = entry;
  } else {
    quickTemplates.push(entry);
  }
  saveQuickTemplates();
  renderQuickTemplates();
}

function renderQuickTemplates() {
  const container = $("quickTemplates");
  const manageBtn = $("btnManageTemplates");
  if (!container || !manageBtn) return;
  container.classList.toggle("managing", managingTemplates);
  manageBtn.textContent = managingTemplates ? "完成" : "管理";
  manageBtn.classList.toggle("active", managingTemplates);

  container.innerHTML = "";
  if (quickTemplates.length === 0) {
    const empty = document.createElement("span");
    empty.className = "hint";
    empty.textContent = "暂无快捷模板，可点击“保存模板”添加。";
    container.appendChild(empty);
    return;
  }

  quickTemplates.forEach((tpl, idx) => {
    const wrap = document.createElement("div");
    wrap.className = "tpl-item";

    const btn = document.createElement("button");
    btn.className = "btn chip tpl-btn";
    btn.textContent = tpl.name;
    btn.title = managingTemplates ? "点击右上角 × 删除" : `载入模板：${tpl.name}`;
    btn.addEventListener("click", () => {
      if (managingTemplates) return;
      applyTemplateSpec(tpl.spec);
      setNotice(`已载入快捷模板：${tpl.name}`);
    });

    const del = document.createElement("button");
    del.className = "tpl-del";
    del.type = "button";
    del.textContent = "×";
    del.title = `删除模板：${tpl.name}`;
    del.addEventListener("click", (e) => {
      e.stopPropagation();
      quickTemplates.splice(idx, 1);
      saveQuickTemplates();
      renderQuickTemplates();
    });

    const exp = document.createElement("button");
    exp.className = "tpl-export";
    exp.type = "button";
    exp.textContent = "↓";
    exp.title = `导出模板：${tpl.name}`;
    exp.addEventListener("click", (e) => {
      e.stopPropagation();
      const blockImages = {};
      const blocksCopy = (tpl.spec.text_blocks || []).map((b, i) => {
        if ((b.kind || "text") === "image" && b.image_data) {
          blockImages[String(i)] = b.image_data.includes(",") ? b.image_data.split(",")[1] : b.image_data;
        }
        return { ...b, image_path: "" };
      });
      const payload = {
        format: "mijia-label-studio",
        version: 3,
        spec: { ...tpl.spec, text_blocks: blocksCopy },
        gap_dots: 4,
      };
      if (Object.keys(blockImages).length > 0) {
        payload.block_images = blockImages;
      }
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      const safeName = (tpl.name || "label").replace(/[\\/:*?"<>|]/g, "_");
      a.download = `${safeName}.mlabel`;
      a.click();
      setNotice(`已导出模板：${safeName}.mlabel`);
    });

    wrap.append(btn, del, exp);
    container.appendChild(wrap);
  });
}

function loadDraft() {
  try {
    const raw = localStorage.getItem(DRAFT_KEY);
    if (!raw) return;
    const saved = JSON.parse(raw);
    if (!saved || typeof saved !== "object") return;
    state.length_mm = saved.length_mm || 40;
    state.margin_dots = saved.margin_dots ?? 6;
    state.smooth = saved.smooth ?? true;
    state.vertical = Boolean(saved.vertical);
    state.text_blocks = migrateLegacySpecToBlocks(saved);
    state.active_block = Math.min(saved.active_block || 0, state.text_blocks.length - 1);
  } catch (_) {}
}

function currentBlock() {
  return state.text_blocks[state.active_block] || state.text_blocks[0];
}

function canvasSize() {
  const len = state.length_mm * 8;
  return state.vertical ? { w: 96, h: len } : { w: len, h: 96 };
}

function buildSpec() {
  const b = currentBlock();
  return {
    mode: "text",
    text: b.text,
    length_mm: state.length_mm,
    font_family: b.font_family,
    font_px: b.font_px,
    bold: b.bold,
    align: b.align,
    autofit: b.autofit,
    margin_dots: state.margin_dots,
    text_blocks: state.text_blocks,
    vertical: Boolean(state.vertical),
  };
}

function formatLayerLabel(blk, idx) {
  const kind = blk.kind || "text";
  if (kind === "qr") {
    const preview = (blk.qr_data || "空白").slice(0, 14);
    return `二维码 ${idx + 1} · ${preview}`;
  }
  if (kind === "image") {
    const preview = (blk.image_name || "未选择").slice(0, 14);
    return `图片 ${idx + 1} · ${preview}`;
  }
  const preview = ((blk.text || "").split("\n")[0] || "空白").slice(0, 12);
  return `文字 ${idx + 1} · ${preview}`;
}

let layerDragState = null;

function closeLayerMenu() {
  $("layerMenu")?.classList.add("hidden");
}

function positionLayerMenu() {
  const menu = $("layerMenu");
  const trigger = $("layerTrigger");
  if (!menu || !trigger || menu.classList.contains("hidden")) return;

  const rect = trigger.getBoundingClientRect();
  const vh = window.innerHeight;
  const vw = window.innerWidth;
  const pad = 8;
  const gap = 4;
  const maxMenuH = 300;

  // Measure natural content height while keeping menu fixed inside viewport
  menu.style.maxHeight = `${maxMenuH}px`;
  menu.style.top = "";
  menu.style.bottom = "";
  const naturalH = Math.min(maxMenuH, menu.scrollHeight || maxMenuH);
  const menuW = Math.max(250, Math.min(320, vw - pad * 2, menu.offsetWidth || 260));

  const spaceBelow = vh - rect.bottom - pad - gap;
  const spaceAbove = rect.top - pad - gap;
  const openAbove = spaceBelow < naturalH && spaceAbove > spaceBelow;

  if (openAbove) {
    menu.classList.add("drop-up");
    menu.style.top = "auto";
    menu.style.bottom = `${Math.max(pad, vh - rect.top + gap)}px`;
    menu.style.maxHeight = `${Math.max(120, Math.min(maxMenuH, spaceAbove))}px`;
  } else {
    menu.classList.remove("drop-up");
    menu.style.bottom = "auto";
    menu.style.top = `${Math.min(vh - 120 - pad, rect.bottom + gap)}px`;
    menu.style.maxHeight = `${Math.max(120, Math.min(maxMenuH, spaceBelow))}px`;
  }

  const left = Math.max(pad, Math.min(rect.left, vw - menuW - pad));
  menu.style.left = `${left}px`;
}

function renderLayerDropdown() {
  const list = $("layerList");
  const triggerText = $("layerTriggerText");
  if (!list || !triggerText) return;

  const activeBlk = currentBlock();
  triggerText.textContent = activeBlk ? formatLayerLabel(activeBlk, state.active_block) : "无元素";

  list.innerHTML = "";
  state.text_blocks.forEach((blk, idx) => {
    const item = document.createElement("div");
    item.className = "layer-item" + (idx === state.active_block ? " active" : "");
    item.dataset.idx = String(idx);

    const handle = document.createElement("span");
    handle.className = "layer-handle";
    handle.textContent = "⋮⋮";
    handle.title = "拖动调整图层顺序";
    handle.addEventListener("pointerdown", (e) => {
      if (state.text_blocks.length <= 1) return;
      e.preventDefault();
      e.stopPropagation();
      list.setPointerCapture(e.pointerId);
      const curIdx = [...list.children].indexOf(item);
      layerDragState = {
        idx: curIdx,
        item,
        pointerId: e.pointerId,
        anchorY: e.clientY,
      };
      item.classList.add("dragging");
      item.style.transform = "translateY(0px) scale(1.01)";
    });

    const label = document.createElement("span");
    label.className = "layer-label";
    label.textContent = formatLayerLabel(blk, idx);

    item.addEventListener("click", () => {
      if (layerDragState) return;
      const curIdx = [...list.children].indexOf(item);
      if (curIdx >= 0 && curIdx < state.text_blocks.length) {
        state.active_block = curIdx;
        closeLayerMenu();
        syncUiFromState();
        drawCanvas();
      }
    });

    item.append(handle, label);
    list.appendChild(item);
  });
  positionLayerMenu();
}

function syncUiFromState() {
  $("lengthMm").value = state.length_mm;
  $("marginDots").value = state.margin_dots;
  $("smoothPreview").checked = state.smooth;

  const rotBtn = $("btnRotateCanvas");
  rotBtn.textContent = state.vertical ? "↻ 竖排打印" : "↻ 横排打印";
  rotBtn.classList.toggle("active", Boolean(state.vertical));
  canvas.classList.toggle("vertical", Boolean(state.vertical));
  canvas.parentElement?.classList.toggle("vertical", Boolean(state.vertical));

  const { w: cw, h: ch } = canvasSize();
  $("blockX").max = String(cw);
  $("blockY").max = String(ch);
  $("blockW").max = String(cw);
  $("blockH").max = String(ch);

  renderLayerDropdown();

  const b = currentBlock();
  const kind = b.kind || "text";
  ["text", "qr", "image"].forEach((k) => {
    $(`config-${k}`).classList.toggle("active", k === kind);
  });

  $("textInput").value = b.text;
  $("fontSize").value = b.font_px;
  $("boldCheck").checked = b.bold;
  $("alignSelect").value = b.align;
  $("valignSelect").value = b.valign || "center";
  $("autofitCheck").checked = b.autofit;

  $("qrData").value = b.qr_data || "";
  $("threshold").value = b.threshold ?? 160;
  $("thresholdVal").textContent = String(b.threshold ?? 160);
  $("ditherCheck").checked = Boolean(b.dither);
  $("imageName").textContent = b.image_name || "支持 PNG / JPG / BMP / WebP";

  $("blockX").value = b.x_dots;
  $("blockY").value = b.y_dots;
  $("blockW").value = b.width_dots;
  $("blockH").value = b.height_dots;

  const fontSel = $("fontFamily");
  if (b.font_family) {
    if (![...fontSel.options].some((o) => o.value === b.font_family)) {
      const opt = document.createElement("option");
      opt.value = b.font_family;
      opt.textContent = b.font_family;
      fontSel.appendChild(opt);
    }
    fontSel.value = b.font_family;
  } else if (fontSel.options.length > 0) {
    b.font_family = fontSel.options[0].value;
    fontSel.value = b.font_family;
  }

  $("btnDelBlock").disabled = state.text_blocks.length <= 1;
  const textCount = state.text_blocks.filter((x) => (x.kind || "text") === "text").length;
  $("btnUniformFont").disabled = textCount <= 1;
}

function updateFontList(families) {
  const sel = $("fontFamily");
  const prev = currentBlock().font_family;
  sel.innerHTML = "";
  families.forEach((name) => {
    const opt = document.createElement("option");
    opt.value = name;
    opt.textContent = name;
    sel.appendChild(opt);
  });
  if (families.includes(prev)) {
    sel.value = prev;
  }
}

function updateBleButtons() {
  const ready = Boolean(bridge);
  const hasWebBle = Boolean(navigator.bluetooth);
  $("btnConnect").disabled = !ready || !hasWebBle || bleBusy || bleConnected;
  $("btnDisconnect").classList.toggle("hidden", !bleConnected);
  $("btnDisconnect").disabled = bleBusy;
  $("btnReconnect").classList.toggle("hidden", bleConnected || !savedBleDevice);
  $("btnReconnect").disabled = !ready || bleBusy;
  if (savedBleDevice) {
    $("btnReconnect").textContent = `重连上次设备 (${savedBleDevice.name || "MJBQDYJ1-WC"})`;
  }
  $("btnPrint").disabled = !ready || !bleConnected || bleBusy || !lastRender;
  $("btnSaveMacro").disabled = !ready || !bleConnected || bleBusy || !lastRender;
  $("btnExportPng").disabled = !lastRender;
  $("btnSaveTpl").disabled = !ready;
  $("btnLoadTpl").disabled = !ready;
}

function handleBleState(s) {
  bleConnected = Boolean(s.connected);
  const statusEl = $("bleStatus");
  statusEl.textContent = bleConnected ? `● 已连接 · ${s.name || "MJBQDYJ1-WC"}` : "○ 尚未连接";
  statusEl.classList.toggle("connected", bleConnected);

  const faults = [];
  if (s.cover_open) faults.push("上盖未合上");
  if (s.lack_paper) faults.push("缺纸");
  if (s.jam) faults.push("卡纸");
  if (s.hot) faults.push("打印头过热");
  const pct = typeof s.battery_pct === "number" && s.battery_pct >= 0 ? `${s.battery_pct}%` : "—";
  const cond = faults.join("、") || (s.printing ? "正在打印" : s.status_known ? "就绪" : "等待状态");
  $("bleBattery").textContent = bleConnected ? `电量 ${pct} · ${cond}` : "电量 — · 状态待连接";
  updateBleButtons();
}

function getLabelRect() {
  const dpr = window.devicePixelRatio || 1;
  const wrap = canvas.parentElement;
  const cw = (wrap ? wrap.clientWidth : canvas.clientWidth) || 640;
  const { w: dotsW, h: dotsH } = canvasSize();
  let scale;
  let ch;
  if (state.vertical) {
    scale = Math.max(1.0, Math.min((cw - 48) / dotsW, 2.2));
    ch = Math.max(240, Math.round(dotsH * scale + 48));
    if (canvas.style.height !== `${ch}px`) {
      canvas.style.height = `${ch}px`;
    }
  } else {
    if (canvas.style.height) {
      canvas.style.height = "";
    }
    ch = canvas.clientHeight || 210;
    scale = Math.max(0.1, Math.min((cw - 48) / dotsW, (ch - 44) / dotsH, 3.0));
  }
  if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
    canvas.width = Math.round(cw * dpr);
    canvas.height = Math.round(ch * dpr);
  }
  const w = dotsW * scale;
  const h = dotsH * scale;
  return {
    dpr,
    cw,
    ch,
    scale,
    x: (cw - w) / 2,
    y: (ch - h) / 2,
    w,
    h,
  };
}

function drawCanvas() {
  const r = getLabelRect();
  ctx.save();
  ctx.scale(r.dpr, r.dpr);
  ctx.clearRect(0, 0, r.cw, r.ch);

  // Subtle dot background
  ctx.fillStyle = "#f4f7f9";
  ctx.fillRect(0, 0, r.cw, r.ch);
  ctx.fillStyle = "#dce5ea";
  for (let y = 16; y < r.ch; y += 16) {
    for (let x = 16; x < r.cw; x += 16) {
      ctx.fillRect(x, y, 1.5, 1.5);
    }
  }

  // White paper card with soft shadow
  ctx.save();
  ctx.shadowColor = "rgba(20, 44, 55, 0.12)";
  ctx.shadowBlur = 12;
  ctx.shadowOffsetY = 3;
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(r.x - 6, r.y - 6, r.w + 12, r.h + 12);
  ctx.restore();

  if (previewImg) {
    ctx.imageSmoothingEnabled = Boolean(state.smooth);
    ctx.drawImage(previewImg, r.x, r.y, r.w, r.h);
  }

  // Draw element overlays (text, QR, image)
  state.text_blocks.forEach((blk, idx) => {
    const bx = r.x + blk.x_dots * r.scale;
    const by = r.y + blk.y_dots * r.scale;
    const bw = blk.width_dots * r.scale;
    const bh = blk.height_dots * r.scale;
    const selected = idx === state.active_block;
    const kind = blk.kind || "text";
    ctx.save();
    ctx.strokeStyle = selected ? "#087f71" : "#9ec2ba";
    ctx.lineWidth = selected ? 2 : 1;
    ctx.setLineDash(selected ? [] : [4, 3]);
    ctx.strokeRect(bx, by, bw, bh);
    if (kind === "image" && !blk.image_path) {
      ctx.fillStyle = "rgba(18, 119, 109, 0.06)";
      ctx.fillRect(bx, by, bw, bh);
      ctx.fillStyle = "#6e808a";
      ctx.font = "11px sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("图片", bx + bw / 2, by + bh / 2);
      ctx.textAlign = "start";
      ctx.textBaseline = "alphabetic";
    }
    ctx.fillStyle = selected ? "#087f71" : "#7fa59d";
    ctx.fillRect(bx, by, 16, 15);
    ctx.fillStyle = "#ffffff";
    ctx.font = "bold 10px sans-serif";
    ctx.fillText(String(idx + 1), bx + 5, by + 11);
    if (selected) {
      const hs = 7;
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = "#087f71";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([]);
      for (const [cx, cy] of [
        [bx, by],
        [bx + bw, by],
        [bx, by + bh],
        [bx + bw, by + bh],
      ]) {
        ctx.fillRect(cx - hs / 2, cy - hs / 2, hs, hs);
        ctx.strokeRect(cx - hs / 2, cy - hs / 2, hs, hs);
      }
    }
    ctx.restore();
  });

  ctx.restore();
}

let renderTimer = null;
function scheduleRender(immediate = false) {
  saveDraft();
  if (renderTimer) clearTimeout(renderTimer);
  if (immediate) {
    doRender();
  } else {
    renderTimer = setTimeout(doRender, 90);
  }
}

function doRender() {
  if (!bridge) return;
  const spec = buildSpec();
  const res = JSON.parse(bridge.render_from_json(JSON.stringify(spec), Boolean(state.smooth)));
  if (!res.ok) {
    lastRender = null;
    previewImg = null;
    drawCanvas();
    $("renderHint").textContent = res.error;
    $("renderHint").className = "hint error";
    updateBleButtons();
    return;
  }
  lastRender = res;
  const { w: dotsW, h: dotsH } = canvasSize();
  $("sizeLabel").textContent = `${dotsW} × ${dotsH} dots · ${state.vertical ? "竖排" : "横排"}热敏黑白`;
  const hintEl = $("renderHint");
  if (res.warnings && res.warnings.length > 0) {
    hintEl.textContent = res.warnings.join("；");
    hintEl.className = "hint warn";
  } else {
    hintEl.textContent = "点击编号框选择元素，拖动调整位置；方向键微调，Shift + 方向键移动 1 mm。";
    hintEl.className = "hint";
  }

  const img = new Image();
  img.onload = () => {
    previewImg = img;
    drawCanvas();
  };
  img.src = `data:image/png;base64,${res.preview_png_b64}`;
  updateBleButtons();
}

function clampBlocks() {
  const { w: maxW, h: maxH } = canvasSize();
  state.text_blocks.forEach((b) => {
    b.width_dots = Math.max(8, Math.min(maxW, b.width_dots));
    b.height_dots = Math.max(8, Math.min(maxH, b.height_dots));
    b.x_dots = Math.max(0, Math.min(maxW - b.width_dots, b.x_dots));
    b.y_dots = Math.max(0, Math.min(maxH - b.height_dots, b.y_dots));
  });
}

function hitCorner(clientX, clientY) {
  const b = currentBlock();
  if (!b) return null;
  const rect = canvas.getBoundingClientRect();
  const px = clientX - rect.left;
  const py = clientY - rect.top;
  const r = getLabelRect();
  const bx = r.x + b.x_dots * r.scale;
  const by = r.y + b.y_dots * r.scale;
  const bw = b.width_dots * r.scale;
  const bh = b.height_dots * r.scale;
  const tol = 8;
  for (const [corner, cx, cy] of [
    ["nw", bx, by],
    ["ne", bx + bw, by],
    ["sw", bx, by + bh],
    ["se", bx + bw, by + bh],
  ]) {
    if (Math.abs(px - cx) <= tol && Math.abs(py - cy) <= tol) {
      return { idx: state.active_block, corner };
    }
  }
  return null;
}

function cornerCursor(corner) {
  return corner === "nw" || corner === "se" ? "nwse-resize" : "nesw-resize";
}

function hitBlock(clientX, clientY) {
  const rect = canvas.getBoundingClientRect();
  const px = clientX - rect.left;
  const py = clientY - rect.top;
  const r = getLabelRect();
  for (let i = state.text_blocks.length - 1; i >= 0; i--) {
    const b = state.text_blocks[i];
    const bx = r.x + b.x_dots * r.scale;
    const by = r.y + b.y_dots * r.scale;
    const bw = b.width_dots * r.scale;
    const bh = b.height_dots * r.scale;
    if (px >= bx - 3 && px <= bx + bw + 3 && py >= by - 3 && py <= by + bh + 3) {
      return i;
    }
  }
  return -1;
}

canvas.addEventListener("pointerdown", (e) => {
  const cornerHit = hitCorner(e.clientX, e.clientY);
  if (cornerHit) {
    e.preventDefault();
    canvas.focus();
    canvas.setPointerCapture(e.pointerId);
    const b = state.text_blocks[cornerHit.idx];
    dragState = {
      mode: "resize",
      idx: cornerHit.idx,
      corner: cornerHit.corner,
      startX: e.clientX,
      startY: e.clientY,
      origX: b.x_dots,
      origY: b.y_dots,
      origW: b.width_dots,
      origH: b.height_dots,
    };
    return;
  }
  const idx = hitBlock(e.clientX, e.clientY);
  if (idx < 0) return;
  e.preventDefault();
  canvas.focus();
  canvas.setPointerCapture(e.pointerId);
  state.active_block = idx;
  const b = currentBlock();
  dragState = {
    mode: "move",
    idx,
    startX: e.clientX,
    startY: e.clientY,
    origX: b.x_dots,
    origY: b.y_dots,
  };
  syncUiFromState();
  drawCanvas();
});

canvas.addEventListener("pointermove", (e) => {
  if (!dragState) {
    const cornerHit = hitCorner(e.clientX, e.clientY);
    if (cornerHit) {
      canvas.style.cursor = cornerCursor(cornerHit.corner);
    } else {
      canvas.style.cursor = hitBlock(e.clientX, e.clientY) >= 0 ? "grab" : "default";
    }
    return;
  }
  const r = getLabelRect();
  const b = state.text_blocks[dragState.idx];
  const { w: maxW, h: maxH } = canvasSize();
  const dx = Math.round((e.clientX - dragState.startX) / r.scale);
  const dy = Math.round((e.clientY - dragState.startY) / r.scale);
  if (dragState.mode === "resize") {
    canvas.style.cursor = cornerCursor(dragState.corner);
    let left = dragState.origX;
    let top = dragState.origY;
    let right = dragState.origX + dragState.origW;
    let bottom = dragState.origY + dragState.origH;
    if (dragState.corner.includes("w")) left = Math.max(0, Math.min(right - 8, dragState.origX + dx));
    if (dragState.corner.includes("e")) right = Math.max(left + 8, Math.min(maxW, dragState.origX + dragState.origW + dx));
    if (dragState.corner.includes("n")) top = Math.max(0, Math.min(bottom - 8, dragState.origY + dy));
    if (dragState.corner.includes("s")) bottom = Math.max(top + 8, Math.min(maxH, dragState.origY + dragState.origH + dy));
    b.x_dots = left;
    b.y_dots = top;
    b.width_dots = right - left;
    b.height_dots = bottom - top;
    $("blockX").value = b.x_dots;
    $("blockY").value = b.y_dots;
    $("blockW").value = b.width_dots;
    $("blockH").value = b.height_dots;
    scheduleRender(true);
    return;
  }
  canvas.style.cursor = "grabbing";
  b.x_dots = Math.max(0, Math.min(maxW - b.width_dots, dragState.origX + dx));
  b.y_dots = Math.max(0, Math.min(maxH - b.height_dots, dragState.origY + dy));
  $("blockX").value = b.x_dots;
  $("blockY").value = b.y_dots;
  scheduleRender(true);
});

canvas.addEventListener("pointerup", () => {
  dragState = null;
  canvas.style.cursor = "default";
});

canvas.addEventListener("keydown", (e) => {
  const map = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
  const delta = map[e.key];
  if (!delta) return;
  e.preventDefault();
  const step = e.shiftKey ? 8 : 1;
  const { w: maxW, h: maxH } = canvasSize();
  const b = currentBlock();
  b.x_dots = Math.max(0, Math.min(maxW - b.width_dots, b.x_dots + delta[0] * step));
  b.y_dots = Math.max(0, Math.min(maxH - b.height_dots, b.y_dots + delta[1] * step));
  syncUiFromState();
  scheduleRender(true);
});

window.addEventListener("resize", () => drawCanvas());

// --- Font loading (CDN default + Local Font Access API + Upload) ---

async function loadDefaultCdnFont() {
  setPill("fontStatus", "正在加载默认中文字体…");
  for (const url of DEFAULT_FONT_URLS) {
    try {
      const resp = await fetch(url);
      if (!resp.ok) continue;
      const bytes = new Uint8Array(await resp.arrayBuffer());
      const res = JSON.parse(bridge.register_font("微软雅黑", "NotoSansSC-Regular.otf", bytes, false, true));
      updateFontList(res.families);
      setPill("fontStatus", "默认中文字体已就绪", "ready");
      return true;
    } catch (_) {}
  }
  setPill("fontStatus", "请读取本机字体或上传字体", "error");
  setNotice("默认在线字体下载失败，请点击左侧“读取本机字体”或“上传本地字体”。", true);
  return false;
}

async function loadLocalFontsViaApi(silent = false) {
  if (typeof window.queryLocalFonts !== "function") {
    if (!silent) {
      setNotice("当前浏览器不支持 Local Font Access API，请使用“上传本地字体”按钮。", true);
    }
    return false;
  }
  try {
    if (!silent) setNotice("正在请求本机字体权限…");
    const fonts = await window.queryLocalFonts();
    const seen = new Map();
    for (const f of fonts) {
      if (!seen.has(f.family)) seen.set(f.family, f);
    }
    const families = [...seen.keys()].sort((a, b) => a.localeCompare(b));
    // Store lazy loaders so we only read font bytes when selected.
    window._localFontHandles = seen;
    const existing = JSON.parse(bridge.list_fonts());
    const merged = [...new Set([...existing, ...families])];
    updateFontList(merged);
    setPill("fontStatus", `已发现 ${families.length} 个本机字体`, "ready");
    if (!silent) {
      setNotice(`已读取 ${families.length} 个本机字体，可在字体下拉框中直接选择。`);
    }
    return true;
  } catch (err) {
    if (!silent) {
      setNotice(`读取本机字体失败：${err.message || err}`, true);
    }
    return false;
  }
}

async function ensureFontLoaded(family) {
  if (!bridge || !family) return false;
  const existing = JSON.parse(bridge.list_fonts());
  if (existing.includes(family)) return true;
  if (window._localFontHandles && window._localFontHandles.has(family)) {
    const handle = window._localFontHandles.get(family);
    const blob = await handle.blob();
    const bytes = new Uint8Array(await blob.arrayBuffer());
    const safe = `${family.replace(/[^a-zA-Z0-9_\u4e00-\u9fff]/g, "_")}.ttf`;
    bridge.register_font(family, safe, bytes, false, false);
    return true;
  }
  return false;
}

async function restoreMissingLocalFonts() {
  if (!bridge) return;
  const existing = new Set(JSON.parse(bridge.list_fonts()));
  const missing = [
    ...new Set(
      state.text_blocks
        .filter((b) => (b.kind || "text") === "text" && b.font_family && !existing.has(b.font_family))
        .map((b) => b.font_family)
    ),
  ];
  if (missing.length === 0) return;
  if (!window._localFontHandles && typeof window.queryLocalFonts === "function") {
    await loadLocalFontsViaApi(true);
  }
  if (!window._localFontHandles) return;
  for (const fam of missing) {
    try {
      await ensureFontLoaded(fam);
    } catch (_) {}
  }
}

// --- Web Bluetooth ---

async function initRememberedDevice() {
  if (!navigator.bluetooth || typeof navigator.bluetooth.getDevices !== "function") return;
  try {
    const lastId = localStorage.getItem(LAST_DEVICE_KEY);
    const devices = await navigator.bluetooth.getDevices();
    if (devices.length === 0) return;
    savedBleDevice = devices.find((d) => d.id === lastId) || devices[0];
    updateBleButtons();
  } catch (_) {}
}

async function connectBleDevice(device) {
  bleBusy = true;
  updateBleButtons();
  setNotice(`正在连接 ${device.name || "MJBQDYJ1-WC"} 并读取状态…`);
  try {
    const res = JSON.parse(await bridge.ble_connect(device));
    if (!res.ok) {
      const msg = res.error || "连接失败";
      setNotice(msg, true);
      $("bleHint").textContent = msg;
      $("bleHint").className = "hint error";
    } else {
      savedBleDevice = device;
      try {
        localStorage.setItem(LAST_DEVICE_KEY, device.id || "");
      } catch (_) {}
      handleBleState(res.state);
      $("bleHint").textContent = "已连接，可随时点击下方打印标签。";
      $("bleHint").className = "hint";
      setNotice("连接成功！确认预览后点击“打印标签”。");
    }
  } catch (err) {
    const msg = `蓝牙连接异常：${err.message || err}`;
    setNotice(msg, true);
    $("bleHint").textContent = msg;
    $("bleHint").className = "hint error";
  } finally {
    bleBusy = false;
    updateBleButtons();
  }
}

// --- UI Event Wiring ---

function bindEvents() {
  document.querySelectorAll('input[type="number"]').forEach((input) => {
    input.addEventListener(
      "wheel",
      (e) => {
        if (input.disabled || input.readOnly || e.deltaY === 0) return;
        e.preventDefault();
        const step = parseFloat(input.step) || 1;
        const mult = e.shiftKey ? 5 : 1;
        const dir = e.deltaY < 0 ? 1 : -1;
        const current = parseFloat(input.value);
        let next = (Number.isNaN(current) ? 0 : current) + dir * step * mult;
        if (input.min !== "") next = Math.max(parseFloat(input.min), next);
        if (input.max !== "") next = Math.min(parseFloat(input.max), next);
        if (Number.isInteger(step)) next = Math.round(next);
        if (String(next) !== input.value) {
          input.value = String(next);
          input.dispatchEvent(new Event("input", { bubbles: true }));
        }
      },
      { passive: false }
    );
  });

  $("lengthMm").addEventListener("input", (e) => {
    const v = Math.max(10, Math.min(150, parseInt(e.target.value, 10) || 40));
    state.length_mm = v;
    clampBlocks();
    syncUiFromState();
    scheduleRender();
  });

  $("marginDots").addEventListener("input", (e) => {
    state.margin_dots = Math.max(0, Math.min(16, parseInt(e.target.value, 10) || 0));
    scheduleRender();
  });

  $("smoothPreview").addEventListener("change", (e) => {
    state.smooth = e.target.checked;
    scheduleRender(true);
  });

  $("btnRotateCanvas").addEventListener("click", () => {
    state.vertical = !state.vertical;
    state.text_blocks.forEach((b) => {
      [b.x_dots, b.y_dots] = [b.y_dots, b.x_dots];
      [b.width_dots, b.height_dots] = [b.height_dots, b.width_dots];
    });
    clampBlocks();
    syncUiFromState();
    scheduleRender(true);
  });

  $("layerTrigger").addEventListener("click", (e) => {
    e.stopPropagation();
    const menu = $("layerMenu");
    const willOpen = menu.classList.contains("hidden");
    menu.classList.toggle("hidden", !willOpen);
    if (willOpen) {
      positionLayerMenu();
    }
  });

  window.addEventListener("resize", positionLayerMenu);
  window.addEventListener(
    "scroll",
    (e) => {
      if (e.target !== $("layerList")) positionLayerMenu();
    },
    true
  );

  document.addEventListener("click", (e) => {
    const dd = $("layerDropdown");
    if (dd && !dd.contains(e.target)) {
      closeLayerMenu();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeLayerMenu();
  });

  const layerList = $("layerList");
  layerList.addEventListener("pointermove", (e) => {
    if (!layerDragState) return;
    const draggedEl = layerDragState.item;
    const dy = e.clientY - layerDragState.anchorY;
    draggedEl.style.transform = `translateY(${dy}px) scale(1.01)`;

    const children = [...layerList.children];
    let targetIdx = layerDragState.idx;
    for (let i = 0; i < children.length; i++) {
      if (children[i] === draggedEl) continue;
      const rect = children[i].getBoundingClientRect();
      const mid = rect.top + rect.height / 2;
      if (i < layerDragState.idx && e.clientY < mid) {
        targetIdx = i;
        break;
      }
      if (i > layerDragState.idx && e.clientY > mid) {
        targetIdx = i;
      }
    }
    if (targetIdx === layerDragState.idx) return;

    // FLIP: capture positions before DOM reorder
    const beforeRects = new Map();
    children.forEach((el) => {
      beforeRects.set(el, el.getBoundingClientRect().top);
    });
    const draggedBeforeTop = draggedEl.getBoundingClientRect().top - dy;

    const activeRef = state.text_blocks[state.active_block];
    const [moved] = state.text_blocks.splice(layerDragState.idx, 1);
    state.text_blocks.splice(targetIdx, 0, moved);
    state.active_block = Math.max(0, state.text_blocks.indexOf(activeRef));

    if (targetIdx > layerDragState.idx) {
      layerList.insertBefore(draggedEl, children[targetIdx].nextSibling);
    } else {
      layerList.insertBefore(draggedEl, children[targetIdx]);
    }
    layerDragState.idx = targetIdx;

    // Keep dragged row smoothly pinned under cursor after its layout slot shifts
    const draggedAfterTop = draggedEl.getBoundingClientRect().top - dy;
    layerDragState.anchorY += draggedAfterTop - draggedBeforeTop;
    const newDy = e.clientY - layerDragState.anchorY;
    draggedEl.style.transform = `translateY(${newDy}px) scale(1.01)`;

    // Animate displaced siblings smoothly into their new slots
    [...layerList.children].forEach((el, i) => {
      el.dataset.idx = String(i);
      el.classList.toggle("active", i === state.active_block);
      const lbl = el.querySelector(".layer-label");
      if (lbl && state.text_blocks[i]) {
        lbl.textContent = formatLayerLabel(state.text_blocks[i], i);
      }
      if (el === draggedEl) return;
      const prevTop = beforeRects.get(el);
      const nextTop = el.getBoundingClientRect().top;
      const delta = prevTop - nextTop;
      if (delta !== 0) {
        el.style.transition = "none";
        el.style.transform = `translateY(${delta}px)`;
        // Force reflow
        el.offsetHeight;
        el.style.transition = "transform 180ms cubic-bezier(0.2, 0.8, 0.2, 1)";
        el.style.transform = "translateY(0px)";
      }
    });

    const activeBlk = currentBlock();
    if (activeBlk) {
      $("layerTriggerText").textContent = formatLayerLabel(activeBlk, state.active_block);
    }
    scheduleRender(true);
  });

  const endLayerDrag = () => {
    if (!layerDragState) return;
    const draggedEl = layerDragState.item;
    layerDragState = null;
    draggedEl.style.transition = "transform 150ms cubic-bezier(0.2, 0.8, 0.2, 1)";
    draggedEl.style.transform = "translateY(0px) scale(1)";
    setTimeout(() => {
      draggedEl.classList.remove("dragging");
      draggedEl.style.transition = "";
      draggedEl.style.transform = "";
      syncUiFromState();
    }, 155);
  };
  layerList.addEventListener("pointerup", endLayerDrag);
  layerList.addEventListener("pointercancel", endLayerDrag);

  $("textInput").addEventListener("input", (e) => {
    currentBlock().text = e.target.value;
    syncUiFromState();
    scheduleRender();
  });

  $("fontFamily").addEventListener("change", async (e) => {
    const fam = e.target.value;
    try {
      await ensureFontLoaded(fam);
      currentBlock().font_family = fam;
      scheduleRender(true);
    } catch (err) {
      setNotice(`字体加载失败：${err.message || err}`, true);
    }
  });

  $("fontSize").addEventListener("input", (e) => {
    currentBlock().font_px = Math.max(8, Math.min(72, parseInt(e.target.value, 10) || 24));
    scheduleRender();
  });

  $("boldCheck").addEventListener("change", (e) => {
    currentBlock().bold = e.target.checked;
    scheduleRender(true);
  });

  $("alignSelect").addEventListener("change", (e) => {
    currentBlock().align = e.target.value;
    scheduleRender(true);
  });

  $("valignSelect").addEventListener("change", (e) => {
    currentBlock().valign = e.target.value;
    scheduleRender(true);
  });

  $("autofitCheck").addEventListener("change", (e) => {
    currentBlock().autofit = e.target.checked;
    scheduleRender(true);
  });

  for (const [id, key] of [
    ["blockX", "x_dots"],
    ["blockY", "y_dots"],
    ["blockW", "width_dots"],
    ["blockH", "height_dots"],
  ]) {
    $(id).addEventListener("input", (e) => {
      currentBlock()[key] = Math.max(0, parseInt(e.target.value, 10) || 0);
      clampBlocks();
      scheduleRender();
    });
  }

  const addElement = (kind) => {
    if (state.text_blocks.length >= 32) return;
    const old = currentBlock();
    const { w: maxW, h: maxH } = canvasSize();
    const m = state.margin_dots;
    let newW, newH;
    if (kind === "qr" || kind === "image") {
      const side = Math.max(24, Math.min(84, maxW - 2 * m, maxH - 2 * m));
      newW = side;
      newH = side;
    } else {
      newW = state.vertical ? maxW - 2 * m : Math.min(120, maxW - 2 * m);
      newH = state.vertical ? Math.min(120, maxH - 2 * m) : maxH - 2 * m;
    }
    state.text_blocks.push(
      normalizeBlock({
        ...old,
        kind,
        text: kind === "text" ? "新文字" : "",
        qr_data: kind === "qr" ? "https://mi.com" : "",
        image_path: "",
        image_name: "",
        image_data: "",
        x_dots: state.vertical ? m : Math.min(old.x_dots + 12, Math.max(0, maxW - newW)),
        y_dots: state.vertical ? Math.min(old.y_dots + 12, Math.max(0, maxH - newH)) : m,
        width_dots: newW,
        height_dots: newH,
      })
    );
    state.active_block = state.text_blocks.length - 1;
    clampBlocks();
    syncUiFromState();
    scheduleRender(true);
  };

  $("btnAddBlock").addEventListener("click", () => addElement("text"));
  $("btnAddQr").addEventListener("click", () => addElement("qr"));
  $("btnAddImage").addEventListener("click", () => addElement("image"));

  $("btnDupBlock").addEventListener("click", () => {
    if (state.text_blocks.length >= 32) return;
    const old = currentBlock();
    state.text_blocks.push({ ...old, x_dots: old.x_dots + 8, y_dots: old.y_dots + 8 });
    state.active_block = state.text_blocks.length - 1;
    clampBlocks();
    syncUiFromState();
    scheduleRender(true);
  });

  $("btnDelBlock").addEventListener("click", () => {
    if (state.text_blocks.length <= 1) return;
    state.text_blocks.splice(state.active_block, 1);
    state.active_block = Math.min(state.active_block, state.text_blocks.length - 1);
    syncUiFromState();
    scheduleRender(true);
  });

  const runLayout = (action, arg = 4) => {
    if (!bridge) return;
    const res = JSON.parse(bridge.apply_layout(JSON.stringify(buildSpec()), action, state.active_block, arg));
    if (!res.ok) {
      setNotice(res.error || "排版失败", true);
      return;
    }
    state.text_blocks = res.text_blocks.map((blk, i) =>
      normalizeBlock({
        ...blk,
        image_name: state.text_blocks[i]?.image_name || "",
        image_data: state.text_blocks[i]?.image_data || "",
      })
    );
    syncUiFromState();
    scheduleRender(true);
  };

  const arrangeBlocks = (horizontal) => {
    const count = state.text_blocks.length;
    const m = state.margin_dots;
    const gap = 4;
    const { w: maxW, h: maxH } = canvasSize();
    const total = (horizontal ? maxW : maxH) - 2 * m;
    const cell = Math.floor((total - gap * (count - 1)) / count);
    if (cell < 8) {
      setNotice("这个方向放不下所有元素，请增加标签长度或减少元素。", true);
      return;
    }
    state.text_blocks.forEach((b, idx) => {
      b.x_dots = horizontal ? m + idx * (cell + gap) : m;
      b.y_dots = horizontal ? m : m + idx * (cell + gap);
      b.width_dots = horizontal ? cell : maxW - 2 * m;
      b.height_dots = horizontal ? maxH - 2 * m : cell;
    });
    syncUiFromState();
    scheduleRender(true);
  };

  $("btnUniformFont").addEventListener("click", () => runLayout("uniform"));
  $("btnSpaceH").addEventListener("click", () => arrangeBlocks(true));
  $("btnSpaceV").addEventListener("click", () => arrangeBlocks(false));

  $("qrData").addEventListener("input", (e) => {
    currentBlock().qr_data = e.target.value;
    syncUiFromState();
    scheduleRender();
  });

  $("btnChooseImage").addEventListener("click", () => $("imageFileInput").click());
  $("imageFileInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file || !bridge) return;
    try {
      const compactUrl = await createCompactImageDataUrl(file, 384);
      const bytes = dataUrlToBytes(compactUrl);
      const b = currentBlock();
      b.image_data = compactUrl;
      b.image_name = file.name;
      b.image_path = bridge.register_image(file.name.replace(/\.[^.]+$/, ".png"), bytes);
      syncUiFromState();
      scheduleRender(true);
    } catch (err) {
      setNotice(`图片读取失败：${err.message || err}`, true);
    } finally {
      e.target.value = "";
    }
  });

  $("btnClearImage").addEventListener("click", () => {
    const b = currentBlock();
    b.image_path = "";
    b.image_name = "";
    b.image_data = "";
    syncUiFromState();
    scheduleRender(true);
  });

  $("threshold").addEventListener("input", (e) => {
    const v = parseInt(e.target.value, 10) || 160;
    currentBlock().threshold = v;
    $("thresholdVal").textContent = String(v);
    scheduleRender();
  });

  $("ditherCheck").addEventListener("change", (e) => {
    currentBlock().dither = e.target.checked;
    scheduleRender(true);
  });

  $("btnManageTemplates").addEventListener("click", () => {
    managingTemplates = !managingTemplates;
    renderQuickTemplates();
  });

  $("btnLocalFonts").addEventListener("click", () => loadLocalFontsViaApi(false));
  $("btnUploadFont").addEventListener("click", () => $("fontFileInput").click());
  $("fontFileInput").addEventListener("change", async (e) => {
    if (!bridge) return;
    for (const file of e.target.files || []) {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const family = file.name.replace(/\.(ttf|otf|ttc)$/i, "");
      const res = JSON.parse(bridge.register_font(family, file.name, bytes, false, false));
      updateFontList(res.families);
      currentBlock().font_family = family;
      setPill("fontStatus", `已载入字体：${family}`, "ready");
    }
    syncUiFromState();
    scheduleRender(true);
  });

  $("btnExportPng").addEventListener("click", () => {
    if (!lastRender) return;
    const a = document.createElement("a");
    a.href = `data:image/png;base64,${lastRender.native_png_b64}`;
    a.download = `mijia-label-${state.length_mm}mm.png`;
    a.click();
  });

  $("btnSaveTpl").addEventListener("click", () => {
    const first = state.text_blocks[0];
    const suggested =
      first?.kind === "text"
        ? (first.text.split("\n")[0] || "").trim().slice(0, 12) || "自定义模板"
        : first?.kind === "qr"
        ? "二维码标签"
        : "自定义模板";
    const name = window.prompt("保存到快捷模板，请输入模板名称：", suggested);
    if (name === null) return;
    const trimmed = name.trim();
    if (!trimmed) return;
    addQuickTemplate(trimmed, buildSpec());
    setNotice(`已保存到快捷模板：${trimmed}`);
  });

  $("btnLoadTpl").addEventListener("click", () => $("tplFileInput").click());
  $("tplFileInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const data = JSON.parse(await file.text());
      const sp = data.spec || data;
      await applyTemplateSpec(sp, data);
      const tplName = file.name.replace(/\.(mlabel|json)$/i, "").trim() || "导入模板";
      addQuickTemplate(tplName, buildSpec());
      setNotice(`已导入并保存到快捷模板：${tplName}`);
    } catch (err) {
      setNotice(`模板解析失败：${err.message || err}`, true);
    } finally {
      e.target.value = "";
    }
  });

  $("btnConnect").addEventListener("click", async () => {
    if (!navigator.bluetooth) {
      setNotice("当前浏览器不支持 Web Bluetooth，请使用 Chrome/Edge 并通过 localhost 或 HTTPS 打开。", true);
      return;
    }
    try {
      const device = await navigator.bluetooth.requestDevice({
        filters: [
          { namePrefix: "xiaomi.printer" },
          { namePrefix: "MJBQDYJ" },
          { namePrefix: "Mijia" },
          { namePrefix: "米家" },
          { services: [SERVICE_UUID] },
        ],
        optionalServices: [SERVICE_UUID],
      });
      await connectBleDevice(device);
    } catch (err) {
      if (err?.name !== "NotFoundError") {
        setNotice(`选择蓝牙设备失败：${err.message || err}`, true);
      }
    }
  });

  $("btnReconnect").addEventListener("click", async () => {
    if (savedBleDevice) {
      await connectBleDevice(savedBleDevice);
    }
  });

  $("btnDisconnect").addEventListener("click", async () => {
    bleBusy = true;
    updateBleButtons();
    try {
      const res = JSON.parse(await bridge.ble_disconnect());
      if (res.ok) {
        handleBleState(res.state);
        setNotice("已断开打印机连接。");
      }
    } finally {
      bleBusy = false;
      updateBleButtons();
    }
  });

  $("btnPrint").addEventListener("click", async () => {
    if (!bridge || !bleConnected || !lastRender) return;
    const copies = Math.max(1, Math.min(99, parseInt($("copies").value, 10) || 1));
    bleBusy = true;
    updateBleButtons();
    $("btnPrint").textContent = "正在发送打印数据…";
    setNotice(`正在打印 ${copies} 份标签…`);
    try {
      const res = JSON.parse(
        await bridge.ble_print(copies, (done, total) => {
          $("btnPrint").textContent = `打印中 ${done}/${total}`;
        })
      );
      if (!res.ok) {
        setNotice(res.error || "打印失败", true);
      } else {
        setNotice(`打印机已确认完成，共 ${res.result.copies} 份。`);
        if (res.result.status) handleBleState(res.result.status);
      }
    } catch (err) {
      setNotice(`打印异常：${err.message || err}`, true);
    } finally {
      bleBusy = false;
      $("btnPrint").textContent = "打印标签";
      updateBleButtons();
    }
  });

  $("btnSaveMacro").addEventListener("click", async () => {
    if (!bridge || !bleConnected || !lastRender) return;
    bleBusy = true;
    updateBleButtons();
    $("btnSaveMacro").textContent = "正在写入机身宏…";
    setNotice("正在将当前标签写入打印机机身宏，请保持连接…");
    try {
      const res = JSON.parse(await bridge.ble_save_macro());
      if (!res.ok) {
        setNotice(res.error || "写入机身宏失败", true);
      } else {
        setNotice("已写入打印机机身宏，双击机身按键即可离线打印。");
        if (res.result?.status) handleBleState(res.result.status);
      }
    } catch (err) {
      setNotice(`写入机身宏异常：${err.message || err}`, true);
    } finally {
      bleBusy = false;
      $("btnSaveMacro").textContent = "⇩ 保存为机身宏（双击离线打印）";
      updateBleButtons();
    }
  });
}

// --- Boot Pyodide ---

async function boot() {
  loadDraft();
  loadQuickTemplates();
  bindEvents();
  renderQuickTemplates();
  syncUiFromState();

  if (!navigator.bluetooth) {
    const secureHint = window.isSecureContext
      ? "当前浏览器未启用 Web Bluetooth（Linux Chrome/Edge 请在 chrome://flags/#enable-experimental-web-platform-features 中启用，或检查蓝牙支持）。"
      : "当前页面非安全上下文，Web Bluetooth 必须通过 http://localhost 或 https:// 访问。";
    $("bleHint").textContent = secureHint;
  }

  try {
    setPill("runtimeStatus", "加载 Pyodide WASM…");
    pyodide = await window.loadPyodide({
      indexURL: "https://cdn.jsdelivr.net/pyodide/v0.27.4/full/",
    });

    setPill("runtimeStatus", "安装 Pillow / pycryptodome / qrcode…");
    await pyodide.loadPackage(["pillow", "pycryptodome", "micropip"]);
    await pyodide.runPythonAsync(`
import micropip
await micropip.install("qrcode")
`);

    setPill("runtimeStatus", "载入项目 Python 模块…");
    const files = [
      ["label_renderer.py", "../label_renderer.py"],
      ["block_layout.py", "../block_layout.py"],
      ["printer_backend.py", "../printer_backend.py"],
      ["bridge.py", "./bridge.py"],
    ];
    for (const [dest, url] of files) {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error(`无法加载 ${url} (HTTP ${resp.status})`);
      pyodide.FS.writeFile(dest, await resp.text());
    }

    bridge = pyodide.pyimport("bridge");
    bridge.set_status_callback((statusJson) => {
      try {
        handleBleState(JSON.parse(statusJson));
      } catch (_) {}
    });

    $("btnLocalFonts").disabled = false;
    $("btnUploadFont").disabled = false;
    setPill("runtimeStatus", "Pyodide 就绪", "ready");

    await loadDefaultCdnFont();
    hydrateBlockImages();
    await restoreMissingLocalFonts();
    await initRememberedDevice();
    syncUiFromState();
    doRender();
    setNotice("就绪！可直接编辑标签、导出 PNG，或连接蓝牙打印机。");
  } catch (err) {
    console.error(err);
    setPill("runtimeStatus", "运行时加载失败", "error");
    setNotice(`初始化失败：${err.message || err}（请确保从项目根目录启动 HTTP 服务并访问 /web/）`, true);
  } finally {
    updateBleButtons();
  }
}

boot();
