(() => {
  let latestTelemetry = null;
  let ws = null;
  let renderedGalleryHash = "";

  const PLATFORM_LABELS = {
    tiktok: "تيك توك (أولوية #1)",
    youtube_shorts: "يوتيوب Shorts (#2)",
    instagram_reels: "إنستغرام Reels (#3)",
    suno_v6: "Suno v6",
    google_ultra: "Google AI Ultra / Flow",
    qwen: "Qwen Chat",
    imagine_art: "ImagineArt",
    meta_vibes: "Meta AI Vibes",
  };

  const ENGINE_LABELS = {
    suno_v6: "Suno v6 (فخامة تراثية)",
    ace_step: "ACE-Step (سريع جداً)",
    diffrhythm: "DiffRhythm (ثوانٍ)",
    lyria3: "Google Lyria 3",
    minimax_music: "MiniMax Music",
    udio: "Udio Fallback",
  };

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.remove("show"), 3200);
  }

  async function api(path, method = "GET", body = null) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (body !== null) opts.body = JSON.stringify(body);
    const res = await fetch(path, opts);
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || "Request failed");
    }
    return res.json();
  }

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  // Render incoming telemetry snapshot
  function render(data) {
    latestTelemetry = data;

    // Header chips & Autopilot button
    document.getElementById("chip-encoder").textContent = data.hw_encoder || "libx264";
    document.getElementById("chip-wal").textContent = (data.sqlite_journal_mode || "wal").toUpperCase();
    document.getElementById("chip-healed").textContent = data.self_healed_selectors ?? 0;

    const apBtn = document.getElementById("btn-autopilot");
    const apLabel = document.getElementById("autopilot-label");
    if (data.autopilot_running) {
      apBtn.classList.add("active");
      apLabel.textContent = "التشغيل الذاتي الكامل 24/7 يعمل الآن";
    } else {
      apBtn.classList.remove("active");
      apLabel.textContent = "تفعيل التشغيل الذاتي الكامل 24/7 (FULL AUTOPILOT)";
    }

    // Speedometer Gauge
    const produced = data.produced_today || 0;
    const target = Math.max(1, data.daily_target || 150);
    const pct = Math.min(1, produced / target);
    const arcLen = 301.6;
    document.getElementById("gauge-fill").style.strokeDashoffset = (arcLen * (1 - pct)).toFixed(1);
    document.getElementById("kpi-produced").textContent = produced;
    document.getElementById("gauge-target-label").textContent = target;

    const targetSlider = document.getElementById("slider-daily-target");
    if (document.activeElement !== targetSlider) {
      targetSlider.value = target;
      document.getElementById("daily-target-val").textContent = target;
    }

    // KPI tiles
    document.getElementById("kpi-speed").textContent = `${data.speed_per_hour || 0} / ساعة`;
    document.getElementById("kpi-published").textContent = data.published_today || 0;
    document.getElementById("kpi-cost").textContent = `$${Number(data.cost_today_usd || 0).toFixed(2)}`;
    document.getElementById("kpi-cost-total").textContent = `$${Number(data.cost_total_usd || 0).toFixed(2)}`;
    document.getElementById("kpi-seeds").textContent = `${data.total_seeds || 0} / ${data.seed_bank_target || 500}`;
    document.getElementById("kpi-inflight").textContent = data.in_flight_count || 0;
    document.getElementById("kpi-queued").textContent = data.queued_count || 0;
    document.getElementById("kpi-workers-count").textContent = data.concurrent_workers || 8;
    document.getElementById("kpi-gemini-keys").textContent = data.gemini_keys_loaded || 0;

    // Workers slider
    const wSlider = document.getElementById("slider-workers");
    if (document.activeElement !== wSlider) {
      wSlider.value = data.concurrent_workers || 8;
      document.getElementById("workers-slider-val").textContent = data.concurrent_workers || 8;
    }

    // Active Video Mode highlight
    const curMode = data.settings?.production?.video_mode || "hybrid_hook_25d";
    document.querySelectorAll("#video-mode-list .mode-option").forEach((el) => {
      el.classList.toggle("selected", el.dataset.mode === curMode);
    });

    renderAudioPriority(data.settings?.production?.audio_engine_priority || []);
    renderRegions(data.settings?.heritage_regions || {}, data.seeds_by_region || {});
    renderStyles(data.settings?.visual_styles || {});
    renderWorkersTable(data.workers || []);
    renderEvents(data.events || []);
    renderAccountsTable(data.accounts || []);
    renderPublishTable(data.publish_records || []);
  }

  function renderAudioPriority(engines) {
    const container = document.getElementById("audio-priority-list");
    const key = engines.join(",");
    if (container.dataset.key === key) return;
    container.dataset.key = key;
    container.innerHTML = "";
    engines.forEach((eng, idx) => {
      const pill = document.createElement("div");
      pill.className = "engine-pill";
      pill.innerHTML = `
        <span class="engine-rank">${idx + 1}</span>
        <span>${ENGINE_LABELS[eng] || eng}</span>
        ${idx > 0 ? `<button class="engine-move" title="رفع الأولوية" data-dir="-1" data-idx="${idx}">▲</button>` : ""}
        ${idx < engines.length - 1 ? `<button class="engine-move" title="خفض الأولوية" data-dir="1" data-idx="${idx}">▼</button>` : ""}
      `;
      container.appendChild(pill);
    });
    container.querySelectorAll(".engine-move").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.idx);
        const dir = Number(btn.dataset.dir);
        const next = [...engines];
        const tmp = next[idx];
        next[idx] = next[idx + dir];
        next[idx + dir] = tmp;
        await api("/api/settings", "POST", { patch: { production: { audio_engine_priority: next } } });
        showToast("تم تحديث أولوية محركات الصوت");
      });
    });
  }

  function renderRegions(regionsCfg, seedCounts) {
    const box = document.getElementById("regions-sliders");
    if (box.dataset.init === "1") {
      Object.entries(regionsCfg).forEach(([key, cfg]) => {
        const badge = document.getElementById(`reg-seed-${key}`);
        if (badge) badge.textContent = `(${seedCounts[key] || 0} بذرة)`;
      });
      return;
    }
    box.dataset.init = "1";
    box.innerHTML = "";
    Object.entries(regionsCfg).forEach(([key, cfg]) => {
      const pct = Math.round((cfg.weight || 0.2) * 100);
      const row = document.createElement("div");
      row.className = "slider-row";
      row.innerHTML = `
        <div>
          <strong>${cfg.label_ar}</strong>
          <div id="reg-seed-${key}" style="font-size:0.75rem;color:var(--ink-muted)">(${seedCounts[key] || 0} بذرة)</div>
        </div>
        <input type="range" min="5" max="70" value="${pct}" data-region="${key}" />
        <strong class="tabular" id="reg-val-${key}">${pct}%</strong>
      `;
      const inp = row.querySelector("input");
      inp.addEventListener("input", () => {
        document.getElementById(`reg-val-${key}`).textContent = `${inp.value}%`;
      });
      inp.addEventListener("change", async () => {
        const w = Number(inp.value) / 100;
        await api("/api/settings", "POST", { patch: { heritage_regions: { [key]: { weight: w } } } });
        showToast(`تم تحديث وزن ${cfg.label_ar}`);
      });
      box.appendChild(row);
    });
  }

  function renderStyles(stylesCfg) {
    const grid = document.getElementById("styles-grid");
    if (grid.dataset.init === "1") return;
    grid.dataset.init = "1";
    grid.innerHTML = "";
    Object.entries(stylesCfg).forEach(([key, cfg]) => {
      const label = document.createElement("label");
      label.className = "style-toggle";
      label.innerHTML = `
        <span>${cfg.label_ar}</span>
        <input type="checkbox" ${cfg.enabled ? "checked" : ""} data-style="${key}" />
      `;
      const cb = label.querySelector("input");
      cb.addEventListener("change", async () => {
        await api("/api/settings", "POST", { patch: { visual_styles: { [key]: { enabled: cb.checked } } } });
        showToast(`تم ${cb.checked ? "تفعيل" : "إيقاف"} نمط ${cfg.label_ar}`);
      });
      grid.appendChild(label);
    });
  }

  function renderWorkersTable(workers) {
    const tbody = document.getElementById("workers-tbody");
    if (!workers.length) {
      tbody.innerHTML = `<tr><td colspan="5" style="color:var(--ink-muted)">السرب جاهز — فعّل التشغيل الذاتي 24/7 لبدء المسارات المتوازية.</td></tr>`;
      return;
    }
    tbody.innerHTML = workers
      .map((w) => {
        const badgeCls =
          w.status === "error" ? "badge-err" : w.status === "idle" || w.status === "stopped" ? "badge-idle" : "badge-ok";
        return `<tr>
          <td><strong>${w.worker_id}</strong></td>
          <td>${w.role}</td>
          <td><span class="badge ${badgeCls}">${w.status}</span></td>
          <td class="tabular">${w.current_job_id || "—"}</td>
          <td class="tabular">${w.tasks_completed || 0}</td>
        </tr>`;
      })
      .join("");
  }

  function renderEvents(events) {
    const feed = document.getElementById("event-feed");
    feed.innerHTML = events
      .map((ev) => {
        const tm = (ev.created_at || "").slice(11, 19);
        return `<div class="event-row">
          <span class="event-time">${tm}</span>
          <span class="event-mod">${ev.module}</span>
          <span>${ev.message}</span>
        </div>`;
      })
      .join("");
  }

  function renderAccountsTable(accounts) {
    const tbody = document.getElementById("accounts-tbody");
    if (!accounts.length) {
      tbody.innerHTML = `<tr><td colspan="7" style="color:var(--ink-muted)">لم تتم إضافة حسابات بعد — أضف حسابات تيك توك وSuno وGoogle Ultra من النموذج أعلاه.</td></tr>`;
      return;
    }
    tbody.innerHTML = accounts
      .map(
        (a) => `<tr>
        <td><strong>${a.name}</strong>${a.proxy_url ? `<div style="font-size:0.73rem;color:var(--ink-muted)">Proxy: متصل</div>` : ""}</td>
        <td>${PLATFORM_LABELS[a.platform] || a.platform}</td>
        <td>${a.role === "publisher" ? "قناة نشر" : "منصة توليد"}</td>
        <td>${a.niche_region}</td>
        <td class="tabular">${a.posts_today} / ${a.daily_cap}</td>
        <td><span class="badge ${a.is_logged_in ? "badge-ok" : "badge-warn"}">${a.is_logged_in ? "جلسة محفوظة" : "بانتظار الدخول"}</span></td>
        <td style="display:flex;gap:6px;flex-wrap:wrap;">
          <button class="btn btn-emerald btn-sm" onclick="window._turathLogin('${a.account_id}')">تسجيل الدخول مرة واحدة</button>
          <button class="btn btn-danger btn-sm" onclick="window._turathDelAcc('${a.account_id}')">حذف</button>
        </td>
      </tr>`
      )
      .join("");
  }

  function renderVideoGallery(videos) {
    const hash = videos.map((v) => v.job_id + v.stage).join("|");
    if (hash === renderedGalleryHash) return;
    renderedGalleryHash = hash;
    const gal = document.getElementById("video-gallery");
    if (!videos.length) {
      gal.innerHTML = `<div style="color:var(--ink-muted)">لا توجد فيديوهات منتَجة بعد — اضغط "إنتاج فيديو فوري الآن" للمعاينة المباشرة.</div>`;
      return;
    }
    gal.innerHTML = videos
      .map(
        (v) => `<article class="video-card">
        <video src="${v.url}" controls preload="metadata" playsinline></video>
        <div class="video-meta">
          <div class="video-title">${v.title || v.job_id}</div>
          <div class="video-sub">${v.visual_style} • ${v.video_mode}</div>
          <div class="video-sub">الحالة: <span class="badge badge-ok">${v.stage}</span> • $${Number(v.cost_usd || 0).toFixed(3)}</div>
        </div>
      </article>`
      )
      .join("");
  }

  function renderPublishTable(records) {
    const tbody = document.getElementById("publish-tbody");
    if (!records.length) {
      tbody.innerHTML = `<tr><td colspan="5" style="color:var(--ink-muted)">لا توجد منشورات بعد — اربط حساب تيك توك/يوتيوب/إنستغرام لبدء النشر التلقائي.</td></tr>`;
      return;
    }
    tbody.innerHTML = records
      .map(
        (r) => `<tr>
        <td>${PLATFORM_LABELS[r.platform] || r.platform}</td>
        <td>${r.account_name || r.account_id}</td>
        <td class="tabular">${r.job_id}</td>
        <td><span class="badge ${r.status === "published" ? "badge-ok" : r.status === "failed" ? "badge-err" : "badge-warn"}">${r.status}</span></td>
        <td>${r.published_url ? `<a class="ext-link" href="${r.published_url}" target="_blank" rel="noopener">فتح المنشور ↗</a>` : "—"}</td>
      </tr>`
      )
      .join("");
  }

  // Interactive Controls
  document.getElementById("btn-autopilot").addEventListener("click", async () => {
    const nextState = !(latestTelemetry && latestTelemetry.autopilot_running);
    try {
      await api("/api/autopilot", "POST", { enabled: nextState });
      showToast(nextState ? "تم تفعيل التشغيل الذاتي الكامل 24/7" : "تم إيقاف السرب مؤقتاً");
    } catch (e) {
      showToast(e.message);
    }
  });

  const targetSlider = document.getElementById("slider-daily-target");
  targetSlider.addEventListener("input", () => {
    document.getElementById("daily-target-val").textContent = targetSlider.value;
    document.getElementById("gauge-target-label").textContent = targetSlider.value;
  });
  targetSlider.addEventListener("change", async () => {
    await api("/api/settings", "POST", { patch: { system: { daily_target_videos: Number(targetSlider.value) } } });
    showToast(`تم ضبط الهدف اليومي على ${targetSlider.value} فيديو/يوم`);
  });

  const wSlider = document.getElementById("slider-workers");
  wSlider.addEventListener("input", () => {
    document.getElementById("workers-slider-val").textContent = wSlider.value;
  });
  wSlider.addEventListener("change", async () => {
    await api("/api/settings", "POST", { patch: { system: { concurrent_workers: Number(wSlider.value) } } });
    showToast(`تم ضبط التوازي على ${wSlider.value} مسارات إنتاج`);
  });

  document.querySelectorAll("#video-mode-list .mode-option").forEach((el) => {
    el.addEventListener("click", async () => {
      await api("/api/settings", "POST", { patch: { production: { video_mode: el.dataset.mode } } });
      showToast(`تم التبديل إلى وضع: ${el.querySelector(".mode-name").textContent}`);
    });
  });

  document.getElementById("btn-save-keys").addEventListener("click", async () => {
    const gKeys = document.getElementById("input-gemini-keys").value.trim();
    const fKey = document.getElementById("input-fal-key").value.trim();
    await api("/api/settings", "POST", {
      patch: {},
      gemini_api_keys: gKeys || null,
      fal_key: fKey || null,
    });
    showToast("تم حفظ وتفعيل مفاتيح API فوراً");
  });

  document.getElementById("btn-trigger-harvest").addEventListener("click", async () => {
    try {
      const r = await api("/api/harvester/trigger", "POST");
      showToast(r.message);
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("btn-trigger-video").addEventListener("click", async () => {
    try {
      const r = await api("/api/jobs/trigger", "POST", { prefer_offline: false });
      showToast(`تم إطلاق إنتاج الفيديو ${r.job_id} — تابع التقدم في سجل الأحداث`);
    } catch (e) {
      showToast(e.message);
    }
  });

  document.getElementById("form-add-account").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/accounts", "POST", {
        name: document.getElementById("acc-name").value,
        role: document.getElementById("acc-role").value,
        platform: document.getElementById("acc-platform").value,
        niche_region: document.getElementById("acc-region").value,
        daily_cap: Number(document.getElementById("acc-cap").value || 8),
        proxy_url: document.getElementById("acc-proxy").value.trim() || null,
      });
      e.target.reset();
      showToast("تم إضافة الحساب مع ملف متصفح دائم معزول");
    } catch (err) {
      showToast(err.message);
    }
  });

  window._turathLogin = async (aid) => {
    try {
      const r = await api(`/api/accounts/${aid}/login`, "POST");
      showToast(r.message);
    } catch (err) {
      showToast(err.message);
    }
  };

  window._turathDelAcc = async (aid) => {
    try {
      await api(`/api/accounts/${aid}`, "DELETE");
      showToast("تم حذف الحساب من الأسطول");
    } catch (err) {
      showToast(err.message);
    }
  };

  let activeEditorJobId = null;
  let activeEditorBlueprint = null;

  function stageLabelAr(item) {
    if (item.stage === "published") return "تم النشر تلقائياً ✓";
    if (item.stage === "cancelled_by_director") return "ملغي بواسطة المخرج";
    if (item.director_hold || item.stage === "held_by_director") return "موقوف لتعديلك ✏️";
    if (item.stage === "grace_window") return `ينشر تلقائياً خلال ${item.grace_remaining_sec || 0}ث ⏳`;
    if (item.stage === "publishing") return "جاري النشر الآن...";
    return "جاهز للنشر المباشر 🚀";
  }

  function renderStudioFeed(items) {
    const hash = items
      .map((v) => `${v.job_id}:${v.stage}:${v.director_hold}:${v.grace_remaining_sec}:${v.updated_at}`)
      .join("|");
    if (hash === renderedGalleryHash) return;
    renderedGalleryHash = hash;
    const gal = document.getElementById("video-gallery");
    if (!items.length) {
      gal.innerHTML = `<div style="color:var(--ink-muted)">لا توجد فيديوهات منتَجة بعد — فعّل التشغيل الذاتي أو اضغط "إنتاج فيديو فوري الآن".</div>`;
      return;
    }
    gal.innerHTML = items
      .map((v) => {
        const title = v.script_summary?.title || v.job_id;
        const styleAr = v.script_summary?.style_label_ar || v.visual_style;
        const dur = v.qa?.duration_sec ? `${Number(v.qa.duration_sec).toFixed(1)}ث` : "";
        const holdBtnLabel = v.director_hold ? "استئناف النشر" : "إيقاف للتعديل";
        const holdNext = !v.director_hold;
        const pubLinks = (v.publications || [])
          .filter((p) => p.url)
          .map((p) => `<a class="ext-link" href="${p.url}" target="_blank" rel="noopener">${p.platform} ↗</a>`)
          .join(" • ");
        return `<article class="studio-card">
          <div class="studio-video-wrap">
            <video src="${v.video_url}?t=${encodeURIComponent(v.updated_at || "")}" controls preload="metadata" playsinline></video>
            <span class="studio-status-pill">${stageLabelAr(v)}</span>
          </div>
          <div class="studio-card-body">
            <div class="video-title">${title}</div>
            <div class="video-sub">${styleAr} • ${dur} • $${Number(v.cost_usd || 0).toFixed(3)}${v.director_edited ? " • مُعدَّل ✏️" : ""}</div>
            ${pubLinks ? `<div class="video-sub">${pubLinks}</div>` : ""}
            <div class="studio-actions-row">
              <button class="btn btn-primary btn-sm" onclick="window._openDirector('${v.job_id}')">تعديل وإعادة إخراج</button>
              <button class="btn btn-sm" onclick="window._holdJob('${v.job_id}', ${holdNext})">${holdBtnLabel}</button>
              <button class="btn btn-emerald btn-sm" onclick="window._publishNow('${v.job_id}')">نشر فوري</button>
              <a class="btn btn-sm" href="${v.video_url}" download="${v.job_id}.mp4" style="text-decoration:none;">تحميل</a>
              <button class="btn btn-danger btn-sm" onclick="window._cancelJob('${v.job_id}')">إلغاء</button>
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  // Override render hook to sync Studio Feed, Grace Window, Cloud HTTPS URL, and Telegram state
  const _origRender = render;
  render = function (data) {
    _origRender(data);
    renderStudioFeed(data.studio_feed || []);

    const tgBadge = document.getElementById("tg-status-badge");
    if (tgBadge) {
      tgBadge.textContent = data.telegram_bot_active ? "تليجرام: متصل وجاهز للأندرويد" : "تليجرام: أضف التوكن للتفعيل";
      tgBadge.className = `badge ${data.telegram_bot_active ? "badge-ok" : "badge-idle"}`;
    }
    const nvLink = document.getElementById("novnc-link");
    if (nvLink && data.novnc_login_url) {
      nvLink.href = data.novnc_login_url;
      nvLink.style.display = "inline-flex";
    }
    const cloudUrlEl = document.getElementById("cloud-url-text");
    if (cloudUrlEl) {
      cloudUrlEl.textContent = data.cloud_public_url || location.origin;
    }
    const graceSec = Number(data.publish_grace_window_sec || 0);
    const graceChip = document.getElementById("studio-grace-chip");
    if (graceChip) {
      graceChip.textContent = graceSec === 0 ? "نشر مباشر فوري (0ث)" : `مهلة مراجعة ${graceSec} ثانية قبل النشر التلقائي`;
    }
    document.querySelectorAll(".grace-pill").forEach((b) => {
      b.classList.toggle("selected", Number(b.dataset.sec) === graceSec);
    });
  };

  // Director Studio Modal Handlers
  document.querySelectorAll(".dtab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".dtab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".dpanel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`dpanel-${btn.dataset.dtab}`).classList.add("active");
    });
  });

  function closeDirectorModal() {
    const m = document.getElementById("director-modal");
    m.classList.remove("open");
    m.setAttribute("aria-hidden", "true");
    activeEditorJobId = null;
  }
  document.getElementById("btn-close-director")?.addEventListener("click", closeDirectorModal);

  window._openDirector = async (jobId) => {
    try {
      const bp = await api(`/api/studio/jobs/${jobId}`);
      activeEditorJobId = jobId;
      activeEditorBlueprint = bp;
      const sc = bp.script;

      document.getElementById("director-modal-title").textContent = `استوديو المخرج — ${sc.metadata?.tiktok_title || jobId}`;
      document.getElementById("director-modal-sub").textContent = `${sc.dialect_label} • ${sc.visual_style_label_ar}`;
      document.getElementById("ed-display-lyrics").value = (sc.display_lyric_lines || sc.lyric_lines || []).join("\n");
      document.getElementById("ed-suno-lyrics").value = (sc.lyric_lines || []).join("\n");
      document.getElementById("ed-visual-style").value = sc.visual_style || "pixar_3d_satire";

      document.getElementById("ed-tiktok-title").value = sc.metadata?.tiktok_title || "";
      document.getElementById("ed-tiktok-tags").value = (sc.metadata?.tiktok_hashtags || []).join(" ");
      document.getElementById("ed-yt-title").value = sc.metadata?.youtube_title || "";
      document.getElementById("ed-yt-desc").value = sc.metadata?.youtube_description || "";
      document.getElementById("ed-ig-caption").value = sc.metadata?.instagram_caption || "";

      const list = document.getElementById("ed-scenes-list");
      list.innerHTML = (sc.scenes || [])
        .map(
          (s) => `<div class="scene-edit-card" data-sidx="${s.scene_index}">
            <div style="font-size:0.82rem; font-weight:800; color:var(--brass);">المشهد #${s.scene_index + 1} (${s.act}) — ${s.lyric_line}</div>
            <div class="scene-edit-grid">
              <div class="field">
                <label>تعبير الشخصية</label>
                <select class="sc-expr">
                  ${["stoic_pride", "dramatic_shock", "sweating_panic", "deadpan_stare", "ecstatic_triumph", "sheepish_grin"]
                    .map((e) => `<option value="${e}" ${s.character_expression === e ? "selected" : ""}>${e}</option>`)
                    .join("")}
                </select>
              </div>
              <div class="field">
                <label>حركة الكاميرا 2.5D</label>
                <select class="sc-motion">
                  ${["crash_zoom", "comic_shake", "whip_pan", "parallax_push", "freeze_frame"]
                    .map((m) => `<option value="${m}" ${s.camera_motion === m ? "selected" : ""}>${m}</option>`)
                    .join("")}
                </select>
              </div>
              <div class="field">
                <label>مؤثر كوميدي بصري</label>
                <select class="sc-fx">
                  ${["none", "speedlines", "shock_flash", "freeze_twist"]
                    .map((f) => `<option value="${f}" ${s.comedy_fx === f ? "selected" : ""}>${f}</option>`)
                    .join("")}
                </select>
              </div>
              <div class="field">
                <label>مؤثر صوتي (-20dB)</label>
                <select class="sc-sfx">
                  ${["none", "vine_shock", "dramatic_whisper", "whip_whoosh", "record_freeze", "punchline_ding"]
                    .map((sf) => `<option value="${sf}" ${s.sfx_cue === sf ? "selected" : ""}>${sf}</option>`)
                    .join("")}
                </select>
              </div>
            </div>
            <div class="field">
              <label>وصف المشهد البصري (Visual Prompt)</label>
              <input class="sc-prompt" type="text" value="${(s.visual_prompt || "").replace(/"/g, "&quot;")}" />
            </div>
          </div>`
        )
        .join("");

      const m = document.getElementById("director-modal");
      m.classList.add("open");
      m.setAttribute("aria-hidden", "false");
    } catch (e) {
      showToast(e.message);
    }
  };

  async function submitDirectorEdits(tier) {
    if (!activeEditorJobId) return;
    const dispLines = document.getElementById("ed-display-lyrics").value.split("\n").map((s) => s.trim()).filter(Boolean);
    const sunoLines = document.getElementById("ed-suno-lyrics").value.split("\n").map((s) => s.trim()).filter(Boolean);
    const scenePatches = Array.from(document.querySelectorAll("#ed-scenes-list .scene-edit-card")).map((card) => ({
      scene_index: Number(card.dataset.sidx),
      character_expression: card.querySelector(".sc-expr").value,
      camera_motion: card.querySelector(".sc-motion").value,
      comedy_fx: card.querySelector(".sc-fx").value,
      sfx_cue: card.querySelector(".sc-sfx").value,
      visual_prompt: card.querySelector(".sc-prompt").value.trim(),
    }));
    const tags = document.getElementById("ed-tiktok-tags").value.split(/\s+/).filter(Boolean);
    const autoPub = document.getElementById("ed-auto-publish").checked;

    showToast("جاري تنفيذ تعديلاتك وإعادة التصدير...");
    try {
      const res = await api(`/api/studio/jobs/${activeEditorJobId}/edit`, "POST", {
        edits: {
          visual_style: document.getElementById("ed-visual-style").value,
          display_lyric_lines: dispLines,
          suno_lyric_lines: sunoLines,
          scenes: scenePatches,
          metadata: {
            tiktok_title: document.getElementById("ed-tiktok-title").value.trim(),
            tiktok_hashtags: tags,
            youtube_title: document.getElementById("ed-yt-title").value.trim(),
            youtube_description: document.getElementById("ed-yt-desc").value.trim(),
            instagram_caption: document.getElementById("ed-ig-caption").value.trim(),
          },
        },
        rerender_tier: tier,
        auto_publish_after: autoPub,
      });
      showToast(`تم التحديث بنجاح خلال ${res.render_elapsed_sec}ث!`);
      closeDirectorModal();
      api("/api/telemetry").then(render).catch(() => {});
    } catch (err) {
      showToast(err.message);
    }
  }

  document.getElementById("btn-rerender-subs")?.addEventListener("click", () => submitDirectorEdits("subtitles_only"));
  document.getElementById("btn-rerender-scenes")?.addEventListener("click", () => submitDirectorEdits("scenes_only"));
  document.getElementById("btn-rerender-full")?.addEventListener("click", () => submitDirectorEdits("full_remix"));

  window._holdJob = async (jobId, hold) => {
    try {
      await api(`/api/studio/jobs/${jobId}/hold`, "POST", { hold });
      showToast(hold ? "تم إيقاف نشر هذا الفيديو لتعديلك (السرب مستمر)" : "تم استئناف النشر التلقائي");
      api("/api/telemetry").then(render).catch(() => {});
    } catch (e) {
      showToast(e.message);
    }
  };

  window._publishNow = async (jobId) => {
    try {
      showToast("جاري النشر الفوري على تيك توك ← شورتس ← ريلز...");
      await api(`/api/studio/jobs/${jobId}/publish-now`, "POST");
      showToast("تم تنفيذ أمر النشر الفوري بنجاح");
      api("/api/telemetry").then(render).catch(() => {});
    } catch (e) {
      showToast(e.message);
    }
  };

  window._cancelJob = async (jobId) => {
    try {
      await api(`/api/studio/jobs/${jobId}/cancel`, "POST");
      showToast("تم إلغاء الفيديو ولن يُنشر");
      api("/api/telemetry").then(render).catch(() => {});
    } catch (e) {
      showToast(e.message);
    }
  };

  document.getElementById("btn-refresh-studio")?.addEventListener("click", () => {
    renderedGalleryHash = "";
    api("/api/telemetry").then(render).catch(() => {});
    showToast("تم تحديث الاستوديو");
  });

  // Grace Window Quick Pills
  document.querySelectorAll(".grace-pill").forEach((pill) => {
    pill.addEventListener("click", async () => {
      const sec = Number(pill.dataset.sec);
      await api("/api/settings", "POST", { patch: { cloud: { publish_grace_window_sec: sec } } });
      showToast(sec === 0 ? "تم التبديل إلى النشر الفوري المباشر (0ث)" : `تم ضبط مهلة المراجعة على ${sec} ثانية`);
    });
  });

  // Cloud URL Copy & Mobile PIN Save
  document.getElementById("btn-copy-cloud-url")?.addEventListener("click", async () => {
    const txt = document.getElementById("cloud-url-text")?.textContent || "";
    try {
      await navigator.clipboard.writeText(txt);
      showToast("تم نسخ رابط الاستوديو السحابي لجوالك");
    } catch (_) {
      showToast(txt);
    }
  });

  document.getElementById("btn-save-pin")?.addEventListener("click", async () => {
    const pin = document.getElementById("input-cloud-pin").value.trim();
    try {
      const r = await api("/api/cloud/pin", "POST", { pin });
      showToast(r.pin_enabled ? "تم تفعيل رمز حماية جوالك السحابي بنجاح" : "تم إلغاء قفل رمز الحماية");
    } catch (e) {
      showToast(e.message);
    }
  });

  // Mobile PIN Lock Check on Startup
  async function initAuthAndConnect() {
    try {
      const st = await api("/api/auth/status");
      if (st.pin_enabled && !st.authenticated) {
        document.getElementById("pin-lock-overlay").style.display = "flex";
        return;
      }
    } catch (_) {}
    document.getElementById("pin-lock-overlay").style.display = "none";
    api("/api/telemetry").then(render).catch(() => {});
    connectWS();

    // Support Telegram direct deep-link: https://.../#studio=<job_id>
    if (location.hash.startsWith("#studio=")) {
      const jid = decodeURIComponent(location.hash.slice("#studio=".length));
      document.querySelector('button[data-tab="gallery"]')?.click();
      setTimeout(() => window._openDirector(jid), 500);
    }
  }

  document.getElementById("btn-pin-unlock")?.addEventListener("click", async () => {
    const pin = document.getElementById("pin-login-input").value.trim();
    const errEl = document.getElementById("pin-login-err");
    errEl.textContent = "";
    try {
      await api("/api/auth/login", "POST", { pin });
      document.getElementById("pin-lock-overlay").style.display = "none";
      initAuthAndConnect();
    } catch (e) {
      errEl.textContent = e.message;
    }
  });

  // Telegram Bot live save
  const btnTg = document.getElementById("btn-save-telegram");
  if (btnTg) {
    btnTg.addEventListener("click", async () => {
      const tok = document.getElementById("input-tg-token").value.trim();
      const chats = document.getElementById("input-tg-chats").value.trim();
      if (!tok) {
        showToast("أدخل توكن بوت تليجرام من @BotFather أولاً");
        return;
      }
      try {
        await api("/api/settings", "POST", {
          patch: { mobile: { telegram_bot_enabled: true } },
          telegram_bot_token: tok,
          telegram_allowed_chat_ids: chats,
        });
        showToast("تم تفعيل التحكم عبر تليجرام الأندرويد — أرسل /start للبوت الآن!");
      } catch (e) {
        showToast(e.message);
      }
    });
  }

  // 7-Dialect Suno Phonetics Lab live preview
  async function runPhoneticsPreview() {
    const sel = document.getElementById("phonetics-dialect-select");
    const out = document.getElementById("phonetics-suno-output");
    const badges = document.getElementById("phonetics-badges");
    if (!sel || !out) return;
    try {
      const res = await api("/api/phonetics/preview", "POST", { region: sel.value });
      out.textContent = res.suno_lyrics;
      badges.innerHTML = `
        <span class="badge ${res.valid ? "badge-ok" : "badge-err"}">${res.valid ? "مطابق لقواعد Suno 100%" : "يحتاج مراجعة"}</span>
        <span class="badge badge-warn">كثافة التشكيل: ${(res.diacritic_density * 100).toFixed(0)}%</span>
        <span class="badge badge-idle">${res.dialect_key === "classical_fusha" ? "تشكيل كامل إجباري + بلا گ/چ" : "تشكيل وظيفي + شدّة + هاء الوقف ه"}</span>
      `;
    } catch (e) {
      showToast(e.message);
    }
  }
  const btnPhon = document.getElementById("btn-test-phonetics");
  if (btnPhon) {
    btnPhon.addEventListener("click", runPhoneticsPreview);
    document.getElementById("phonetics-dialect-select")?.addEventListener("change", runPhoneticsPreview);
    runPhoneticsPreview();
  }

  // Android PWA Install prompt + Service Worker
  let deferredPrompt = null;
  const btnInstall = document.getElementById("btn-install-pwa");
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;
    if (btnInstall) btnInstall.style.display = "inline-flex";
  });
  if (btnInstall) {
    btnInstall.addEventListener("click", async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      await deferredPrompt.userChoice;
      deferredPrompt = null;
      btnInstall.style.display = "none";
    });
  }
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // WebSocket live telemetry loop with auto-reconnect
  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws/telemetry`);
    const dot = document.getElementById("ws-dot");
    ws.onopen = () => dot.classList.remove("offline");
    ws.onmessage = (evt) => {
      try {
        render(JSON.parse(evt.data));
      } catch (_) {}
    };
    ws.onclose = () => {
      dot.classList.add("offline");
      setTimeout(connectWS, 2500);
    };
  }

  initAuthAndConnect();
})();
