import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { BRAND_LABEL, CATEGORY_LABEL, TIER_LABEL, type CaseSummary } from "../api";
import {
  useBatchRenderCases,
  useBatchUpgradeCases,
  useCases,
  useScanLatest,
  useStats,
  useTriggerScan,
} from "../hooks/queries";
import { Bar, CategoryPill, Ico, ReviewPill, TierPill } from "../components/atoms";
import { WorkflowWizard } from "../components/WorkflowWizard";
import { useBrand, useSelectedBrand } from "../lib/brand-context";
import { useBatchJobToastStore } from "../lib/batch-job-toast";
import {
  FEATURED_STRIP_MODULE_KEYS,
  LANLANLI_ASSETS,
  LANLANLI_MODULES,
  LANLANLI_MODULE_BY_KEY,
} from "../lib/lanlanli-modules";
import { deriveLanes, isHeld, isToday, readLastVisitedCase, type LaneDef } from "../lib/work-queue";

const MAX_BATCH_RENDER = 50;
const MAX_BATCH_UPGRADE = 50;

function formatTime(iso: string | null | undefined) {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", { hour12: false });
}

const CAT_COLORS: Record<string, string> = {
  body: "var(--cat-body)",
  standard_face: "var(--cat-stdface)",
  non_labeled: "var(--cat-nonlabeled)",
  fragment_only: "var(--cat-fragment)",
  unsupported: "var(--cat-unsupported)",
};
const TIER_COLORS: Record<string, string> = {
  tri: "var(--tier-tri)",
  bi: "var(--tier-bi)",
  single: "var(--tier-single)",
  "body-dual-compare": "var(--tier-bdc)",
  unsupported: "var(--tier-unsup)",
};

export default function Dashboard() {
  const { t } = useTranslation("dashboard");
  const { t: tc } = useTranslation("common");
  const [wizardOpen, setWizardOpen] = useState(false);
  const [activeModKey, setActiveModKey] = useState<string>("single-area-adjustment");
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);

  const statsQ = useStats();
  const latestQ = useScanLatest();
  const recentQ = useCases({ limit: 8 });
  const allQ = useCases({ limit: 2000 });
  const scanMut = useTriggerScan();

  const statsLoaded = Boolean(statsQ.data);
  useEffect(() => {
    const root = scrollContainerRef.current;
    if (!root) return;
    const targets = Array.from(root.querySelectorAll<HTMLElement>("[data-ll-reveal]"));
    if (targets.length === 0) return;

    const prefersReduced =
      typeof window !== "undefined" &&
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    if (prefersReduced || typeof IntersectionObserver === "undefined") {
      for (const el of targets) el.setAttribute("data-ll-revealed", "true");
      return;
    }

    const rootRect = root.getBoundingClientRect();
    for (const el of targets) {
      if (el.getBoundingClientRect().top < rootRect.bottom + 80) {
        el.setAttribute("data-ll-revealed", "true");
      }
    }
    root.setAttribute("data-ll-reveal-ready", "true");

    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            entry.target.setAttribute("data-ll-revealed", "true");
            observer.unobserve(entry.target);
          }
        }
      },
      { root, rootMargin: "100px 0px", threshold: 0.01 }
    );

    for (const el of targets) {
      if (el.getAttribute("data-ll-revealed") !== "true") observer.observe(el);
    }
    return () => observer.disconnect();
  }, [statsLoaded]);

  const stats = statsQ.data;
  const latest = latestQ.data;
  const recent = recentQ.data ?? [];
  const scanning = scanMut.isPending;

  const lanes: LaneDef[] = useMemo(() => deriveLanes(allQ.data ?? []), [allQ.data]);
  const lastVisited = readLastVisitedCase();

  const brand = useBrand();
  const selectedBrand = useSelectedBrand();
  const batchRenderMut = useBatchRenderCases();
  const batchUpgradeMut = useBatchUpgradeCases();
  const showBatchToast = useBatchJobToastStore((s) => s.show);

  const laneTargets = (laneKey: string): CaseSummary[] => {
    const live = (allQ.data ?? []).filter((c) => !isHeld(c));
    if (laneKey === "pendingReview") return live.filter((c) => c.review_status === "pending");
    if (laneKey === "todayNew") return live.filter((c) => isToday(c.last_modified));
    return [];
  };

  const handleBatchRenderLane = (laneKey: string) => {
    let target = laneTargets(laneKey);
    if (target.length === 0) return;
    if (target.length > MAX_BATCH_RENDER) {
      const ok = window.confirm(
        t("queue.confirmRenderOver", { count: target.length, max: MAX_BATCH_RENDER })
      );
      if (!ok) return;
      target = target.slice(0, MAX_BATCH_RENDER);
    } else {
      const ok = window.confirm(t("queue.confirmRender", { count: target.length, brand }));
      if (!ok) return;
    }
    batchRenderMut.mutate(
      {
        caseIds: target.map((c) => c.id),
        payload: { brand, template: "tri-compare", semantic_judge: "auto" },
      },
      {
        onSuccess: (data) => {
          showBatchToast("render", data.batch_id, target.length);
        },
      }
    );
  };

  const handleBatchUpgradeLane = (laneKey: string) => {
    let target = laneTargets(laneKey);
    if (target.length === 0) return;
    if (target.length > MAX_BATCH_UPGRADE) {
      const ok = window.confirm(
        t("queue.confirmUpgradeOver", { count: target.length, max: MAX_BATCH_UPGRADE })
      );
      if (!ok) return;
      target = target.slice(0, MAX_BATCH_UPGRADE);
    } else {
      const ok = window.confirm(t("queue.confirmUpgrade", { count: target.length, brand }));
      if (!ok) return;
    }
    batchUpgradeMut.mutate(
      { caseIds: target.map((c) => c.id), brand },
      {
        onSuccess: (data) => {
          showBatchToast("upgrade", data.batch_id, target.length);
        },
      }
    );
  };

  const handleScan = (mode: "full" | "incremental") => {
    scanMut.mutate(mode);
  };

  if (!stats) {
    return <div className="empty">{t("loading")}</div>;
  }

  const reviewCounts = stats.by_review_status ?? {};
  const unreviewed = reviewCounts.unreviewed ?? 0;
  const pending = reviewCounts.pending ?? 0;
  const recheck = reviewCounts.needs_recheck ?? 0;
  const reviewed = reviewCounts.reviewed ?? 0;
  const total = stats.total || 1;
  const unrevPct = Math.round((unreviewed / total) * 1000) / 10;
  const reviewedPct = stats.total > 0 ? Math.round((reviewed / total) * 1000) / 10 : 0;

  const catEntries = Object.entries(stats.by_category as Record<string, number>).sort((a, b) => b[1] - a[1]);
  const tierEntries = Object.entries(stats.by_tier).sort((a, b) => b[1] - a[1]);
  const tierTotal = Object.values(stats.by_tier).reduce((a, b) => a + b, 0);
  const unassignedTier = stats.total - tierTotal;

  const activeMod = LANLANLI_MODULE_BY_KEY[activeModKey] ?? LANLANLI_MODULES[0];
  const modPrefix = `exhibition.modules.${activeMod.key}`;

  return (
    <div
      ref={scrollContainerRef}
      className="ll-gallery-scroll ll-grid-paper"
      data-testid={stats.total === 0 ? "dashboard-cold-start" : "dashboard-exhibition"}
    >
      <div className="ll-container">
        {/* SECTION A: NEW ASIAN FACE TRANSPARENT CAPSULE HERO */}
        <section className="ll-hero-stage">
          <img className="ll-hero-bg" src={LANLANLI_ASSETS.capsuleHero} alt="" />
          <div className="ll-hero-scrim" aria-hidden="true" />

          <div className="ll-hero-overlay">
            <div className="ll-hero-top-row">
              <div className="ll-pixel-stamp">
                <span>{t("exhibition.heroStampTop")}</span>
                <span>{t("exhibition.heroStampBottom")}</span>
              </div>
            </div>

            <div className="ll-hero-center">
              <div className="ll-hero-title-group">
                <h1 className="page-title ll-hero-cn">
                  <span className="ll-cn-row">
                    <span>{t("exhibition.heroTitleLine1A")}</span>
                    <span className="ll-cn-gap" />
                    <span>{t("exhibition.heroTitleLine1B")}</span>
                  </span>
                  <span className="ll-cn-row">
                    <span>{t("exhibition.heroTitleLine2")}</span>
                  </span>
                </h1>
                <svg className="ll-glitch-blocks" viewBox="0 0 120 42" width="104" height="36" aria-hidden="true">
                  <rect x="0" y="26" width="16" height="16" fill="#000" opacity="0.72" />
                  <rect x="16" y="16" width="22" height="26" fill="#1a1a1a" opacity="0.58" />
                  <rect x="38" y="8" width="18" height="34" fill="#000" opacity="0.8" />
                  <rect x="56" y="20" width="26" height="22" fill="#2a2a2a" opacity="0.45" />
                  <rect x="26" y="4" width="8" height="8" fill="#000" />
                  <rect x="64" y="10" width="6" height="6" fill="#00C838" className="ll-glitch-green-dot" />
                </svg>
              </div>

              <div className="ll-hero-en-row">
                <div className="ll-who-text">
                  WHO
                  <br />
                  ARE YOU
                </div>
                <span className="ll-oval-question" aria-hidden="true">
                  ?
                </span>
              </div>
            </div>

            <div className="ll-hero-bottom-row">
              <p className="ll-hero-subcopy">{t("exhibition.heroSubcopy")}</p>
              <div className="ll-hero-cta-group">
                <button
                  type="button"
                  className="ll-btn-ghost-hero"
                  onClick={() => handleScan("full")}
                  disabled={scanning}
                >
                  <Ico name="scan" size={12} />
                  <span>{scanning ? t("scan.scanning") : t("coldStart.scanPrimary")}</span>
                </button>
                <button
                  type="button"
                  className="ll-btn-ghost-hero"
                  onClick={() => handleScan("incremental")}
                  disabled={scanning}
                >
                  <Ico name="refresh" size={12} />
                  <span>{scanning ? t("scan.scanning") : t("coldStart.scanSecondary")}</span>
                </button>
                <Link to="/tools" className="ll-step-cta" data-testid="cold-start-studio-btn">
                  <span className="ll-step-cta-main">
                    <span className="ll-step-cta-text">
                      <strong>{t("exhibition.heroEnterCn")}</strong>
                      <small>{t("exhibition.heroEnterEn")}</small>
                    </span>
                    <span className="ll-step-cta-arrow">→</span>
                  </span>
                </Link>
              </div>
            </div>
          </div>
        </section>

        {/* SECTION B: 6 REAL AI FEATURE COMPONENT ILLUSTRATIONS SHOWCASE */}
        <section className="ll-showcase-section ll-reveal" id="componentShowcase" data-ll-reveal>
          <div className="ll-section-rule-bar">
            <div className="ll-rule-left">
              <span className="ll-mono-idx">{t("exhibition.modulesIdx")}</span>
              <h2>{t("exhibition.modulesTitle")}</h2>
            </div>
            <div className="ll-cat-blocks" role="tablist">
              {LANLANLI_MODULES.map((m) => (
                <button
                  key={m.key}
                  type="button"
                  role="tab"
                  aria-selected={activeModKey === m.key}
                  className={`ll-cat-block${activeModKey === m.key ? " active" : ""}`}
                  onClick={() => setActiveModKey(m.key)}
                >
                  {t(`exhibition.modules.${m.key}.tab` as never)}
                </button>
              ))}
            </div>
          </div>

          <div className="ll-module-stage">
            <div key={`copy-${activeMod.key}`} className="ll-module-copy ll-module-copy-enter">
              <div className="ll-module-head">
                <span className="ll-module-en">{t(`${modPrefix}.en` as never)}</span>
                <h3 className="ll-module-cn">{t(`${modPrefix}.cn` as never)}</h3>
              </div>

              <div className="ll-hollow-list">
                {([1, 2, 3] as const).map((n) => (
                  <div key={n} className="ll-hollow-row" style={{ animationDelay: `${n * 45}ms` }}>
                    <span className="ll-hollow-circle" aria-hidden="true" />
                    <div>
                      <div className="ll-hl-text">{t(`${modPrefix}.s${n}Hl` as never)}</div>
                      <p>{t(`${modPrefix}.s${n}Sub` as never)}</p>
                    </div>
                  </div>
                ))}
              </div>

              <div className="ll-warm-notice">
                <div className="ll-warm-notice-head">
                  <span>{t("exhibition.guardrailTitle")}</span>
                  <span className="ll-mono-green">{t(`${modPrefix}.badge` as never)}</span>
                </div>
                <p>{t(`${modPrefix}.guardrail` as never)}</p>
              </div>

              <div className="ll-module-foot">
                <div className="ll-module-stat-inline">
                  <span>{t("exhibition.specLabel")}</span>
                  <strong>{t(`${modPrefix}.specLine` as never)}</strong>
                </div>
                <Link to={`/tools?tool=${encodeURIComponent(activeMod.key)}`} className="ll-step-cta">
                  <span className="ll-step-cta-main">
                    <span className="ll-step-cta-text">
                      <strong>{t(`${modPrefix}.launchCn` as never)}</strong>
                      <small>{t(`${modPrefix}.launchEn` as never)}</small>
                    </span>
                    <span className="ll-step-cta-arrow">→</span>
                  </span>
                </Link>
              </div>
            </div>

            <div className="ll-module-visual">
              <div className="ll-visual-tag-row">
                <span className="ll-black-tag-static">{activeMod.serial}</span>
                <span className="ll-mono-dim">{activeMod.code}</span>
              </div>
              <div key={`vis-${activeMod.key}`} className="ll-floating-object-wrap ll-module-visual-enter">
                <img
                  src={activeMod.img}
                  alt={t(`${modPrefix}.cn` as never)}
                  className="ll-floating-object ll-cutout-img"
                />
                <div className="ll-electric-blue-ring" aria-hidden="true" />
              </div>
            </div>
          </div>

          <div className="ll-comp-strip">
            {FEATURED_STRIP_MODULE_KEYS.map((key) => {
              const mod = LANLANLI_MODULE_BY_KEY[key];
              return (
                <button
                  key={key}
                  type="button"
                  className={`ll-comp-mini${activeModKey === key ? " active" : ""}`}
                  onClick={() => setActiveModKey(key)}
                >
                  <span className="ll-comp-mini-media">
                    <img
                      src={mod.img}
                      alt={t(`exhibition.modules.${key}.tab` as never)}
                      className="ll-cutout-img"
                    />
                  </span>
                  <span className="ll-comp-mini-meta">
                    <span>{mod.idx}</span>
                    <strong>{t(`exhibition.modules.${key}.tab` as never)}</strong>
                  </span>
                </button>
              );
            })}
          </div>
        </section>

        {/* SECTION C: REAL CLINIC ENGINE, LIQUID CHROME SCULPTURE, REVIEW RULER & 6 LINE-ART CAPABILITIES */}
        <section className="ll-lab-account-section ll-reveal" data-ll-reveal>
          <div className="ll-account-top-rule">
            <span className="ll-mono-idx">{t("exhibition.engineIdx")}</span>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              {latest?.scan?.completed_at && (
                <span className="ll-mono-dim">
                  {t("subtitle.lastScanPrefix")} {formatTime(latest.scan.completed_at)}
                </span>
              )}
              {stats.total > 0 && (
                <button
                  type="button"
                  className="btn sm primary"
                  onClick={() => setWizardOpen((v) => !v)}
                >
                  <Ico name="split" size={11} />
                  <span>{t("wizard.trigger")}</span>
                </button>
              )}
            </div>
          </div>

          <div className="ll-account-grid">
            <div className="ll-account-identity">
              <div className="ll-identity-row">
                <div className="ll-identity-text">
                  <span className="ll-identity-greet">{t("exhibition.welcome")}</span>
                  <div className="ll-identity-title">
                    {selectedBrand ? `${BRAND_LABEL[selectedBrand] ?? selectedBrand} ` : `${tc("brand.title")} `}
                    {t("exhibition.labSuffix")}
                  </div>
                  <div className="ll-identity-id">
                    {t("exhibition.workspaceMeta", { total: stats.total, pct: reviewedPct })}
                  </div>
                  <div style={{ display: "flex", gap: 8, marginTop: 6 }}>
                    <Link to="/tools" className="btn sm primary">
                      {t("exhibition.openStudioBtn")}
                    </Link>
                    <Link to="/cases" className="btn sm">
                      {t("exhibition.openCasesLink")}
                    </Link>
                  </div>
                </div>
                <figure className="ll-chrome-frame">
                  <img src={LANLANLI_ASSETS.chromeSculpture} alt="" />
                </figure>
              </div>

              {/* Real Library Review Status Ruler (100% live counts + real /cases?review_status=... links) */}
              <div className="ll-tier-block">
                <div className="ll-tier-head">
                  <strong>{t("exhibition.reviewRulerTitle")}</strong>
                </div>
                <div className="ll-tier-ruler">
                  <div className="ll-tier-line" />
                  <Link
                    to="/cases?review_status=unreviewed"
                    className={`ll-tier-stop${unreviewed > 0 ? " active" : ""}`}
                  >
                    <span>
                      {t("worktray.unreviewed")} ({unreviewed})
                    </span>
                    <i className="ll-sq" />
                  </Link>
                  <Link
                    to="/cases?review_status=pending"
                    className={`ll-tier-stop${pending > 0 ? " active" : ""}`}
                  >
                    <span>
                      {t("worktray.pending")} ({pending})
                    </span>
                    <i className="ll-sq" />
                  </Link>
                  <Link
                    to="/cases?review_status=needs_recheck"
                    className={`ll-tier-stop${recheck > 0 ? " active" : ""}`}
                  >
                    <span>
                      {t("worktray.recheck")} ({recheck})
                    </span>
                    <i className="ll-sq" />
                  </Link>
                  <Link
                    to="/cases?review_status=reviewed"
                    className={`ll-tier-stop${reviewed > 0 ? " active" : ""}`}
                  >
                    <span>
                      {t("worktray.reviewed")} ({reviewed})
                    </span>
                    <i className="ll-sq" />
                  </Link>
                </div>
              </div>
            </div>

            {/* Right: 3-Column 1px Line-Art Real Stats */}
            <div className="ll-account-metrics">
              <div className="ll-metrics-header-tag">
                <Link to="/quality" className="ll-black-corner-link">
                  {t("exhibition.viewQuality")}
                </Link>
              </div>
              <div className="ll-metrics-three">
                <div className="ll-metric-illus-col">
                  <svg viewBox="0 0 64 56" width="52" height="46" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
                    <circle cx="24" cy="24" r="15" fill="#F0F0F0" />
                    <circle cx="38" cy="31" r="15" fill="#FFFFFF" />
                    <path d="M38 22v18M29 31h18" strokeWidth="1.15" />
                    <circle cx="38" cy="31" r="3.5" fill="#FFFFFF" strokeWidth="1.15" />
                  </svg>
                  <div className="ll-metric-label">
                    {t("exhibition.metricSubregions")} <strong>35</strong>
                  </div>
                </div>
                <div className="ll-metric-illus-col">
                  <svg viewBox="0 0 64 56" width="52" height="46" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true">
                    <ellipse cx="32" cy="17" rx="17" ry="6.5" fill="#FFFFFF" />
                    <path d="M15 17v9c0 3.6 7.6 6.5 17 6.5s17-2.9 17-6.5v-9" />
                    <path d="M15 26v9c0 3.6 7.6 6.5 17 6.5s17-2.9 17-6.5v-9" />
                    <path d="M15 35v7c0 3.6 7.6 6.5 17 6.5s17-2.9 17-6.5v-7" />
                  </svg>
                  <div className="ll-metric-label">
                    {t("exhibition.metricCases")} <strong>{stats.total}</strong>
                  </div>
                </div>
                <div className="ll-metric-illus-col">
                  <div className="ll-metric-big-title">{t("exhibition.metricReviewTitle")}</div>
                  <div className="ll-metric-big-num">{reviewedPct}%</div>
                  <Link to="/cases" className="ll-underline-link">
                    {t("exhibition.openCasesLink")}
                  </Link>
                </div>
              </div>
            </div>
          </div>

          {/* 6 Fine 1px Line-Art Capability Shortcuts */}
          <div className="ll-unlock-bar">
            <div className="ll-unlock-head">
              <span className="ll-unlock-title">{t("exhibition.capTitle")}</span>
              <span className="ll-unlock-level">{t("exhibition.capLevel")}</span>
            </div>
            <div className="ll-six-icons">
              <Link to="/tools?tool=single-area-adjustment" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <path d="M9 17l15-7 15 7-15 7-15-7z" />
                  <path d="M9 17v15l15 7 15-7V17" />
                  <path d="M24 24v15" />
                </svg>
                <span>{t("exhibition.caps.subregions")}</span>
              </Link>
              <Link to="/tools?tool=prevsim" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <rect x="11" y="14" width="26" height="24" />
                  <path d="M18 14v-3a6 6 0 0 1 12 0v3" />
                  <circle cx="24" cy="26" r="4" />
                </svg>
                <span>{t("exhibition.caps.prevsim")}</span>
              </Link>
              <Link to="/tools?tool=free-image" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <path d="M24 7l4 5 6-2 1 6 6 3-3 5 3 5-6 3-1 6-6-2-4 5-4-5-6 2-1-6-6-3 3-5-3-5 6-3 1-6 6 2 4-5z" />
                  <text x="24" y="27" textAnchor="middle" fontFamily="Inter, sans-serif" fontSize="8.5" fontWeight="500" fill="currentColor" stroke="none">RAW</text>
                </svg>
                <span>{t("exhibition.caps.rawSkin")}</span>
              </Link>
              <Link to="/tools?tool=ai-retouch" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <rect x="11" y="18" width="26" height="20" />
                  <path d="M9 14h30v4H9z" />
                  <path d="M24 14v24" />
                </svg>
                <span>{t("exhibition.caps.retouch")}</span>
              </Link>
              <Link to="/quality" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <ellipse cx="30" cy="14" rx="8" ry="3.2" />
                  <path d="M22 14v7c0 1.8 3.6 3.2 8 3.2s8-1.4 8-3.2v-7" />
                  <path d="M9 32h11l5 3h11c2 0 3 3-1 4H21l-12-3v-4z" />
                </svg>
                <span>{t("exhibition.caps.quality")}</span>
              </Link>
              <Link to="/cases" className="ll-six-item">
                <svg viewBox="0 0 48 48" width="38" height="38" fill="none" stroke="currentColor" strokeWidth="1.2" aria-hidden="true">
                  <path d="M16 10l-7 8 4 4 3-3v20h16V19l3 3 4-4-7-8-4 4h-8l-4-4z" />
                  <path d="M24 14v25" />
                  <path d="M16 26h16" />
                </svg>
                <span>{t("exhibition.caps.cases")}</span>
              </Link>
            </div>
          </div>
        </section>

        {/* REAL LIBRARY PRODUCTION TABLES (Shown seamlessly when indexed cases > 0) */}
        {stats.total > 0 && (
          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 18 }}>
            {wizardOpen && (
              <div style={{ gridColumn: "1 / span 2" }}>
                <WorkflowWizard onClose={() => setWizardOpen(false)} />
              </div>
            )}

            <div className="card" style={{ gridColumn: "1 / span 2" }}>
              <div className="card-h">
                <div className="t">
                  <Ico name="split" size={14} />
                  {t("queue.title")}
                  <span className="badge">{t("queue.byROI")}</span>
                </div>
                <div className="meta" style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  {lastVisited != null && (
                    <Link to={`/cases/${lastVisited}`} className="btn sm">
                      <Ico name="arrow" size={11} />
                      {t("queue.lastVisit", { id: lastVisited })}
                    </Link>
                  )}
                  <span>
                    {allQ.isLoading ? t("queue.counting") : t("queue.totalCases", { n: allQ.data?.length ?? 0 })}
                  </span>
                </div>
              </div>
              <div className="card-b" style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 10 }}>
                {lanes.map((lane) => (
                  <Link key={lane.key} to={lane.route} className="stat-tile" style={{ display: "grid", gap: 4 }}>
                    <div className="lbl">{lane.label}</div>
                    <div className="v" style={{ fontSize: 30 }}>{lane.count}</div>
                    <div className="sub" style={{ fontSize: 10.5 }}>{lane.desc}</div>
                    {(lane.key === "pendingReview" || lane.key === "todayNew") && lane.count > 0 && (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
                        <button
                          type="button"
                          className="btn sm"
                          onClick={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            handleBatchRenderLane(lane.key);
                          }}
                          disabled={batchRenderMut.isPending}
                          style={{ fontSize: 11, padding: "3px 8px" }}
                        >
                          {lane.count > MAX_BATCH_RENDER
                            ? t("queue.batchRenderLimit", { max: MAX_BATCH_RENDER })
                            : t("queue.batchRender", { n: lane.count })}
                        </button>
                        <button
                          type="button"
                          className="btn sm"
                          onClick={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            handleBatchUpgradeLane(lane.key);
                          }}
                          disabled={batchUpgradeMut.isPending}
                          style={{ fontSize: 11, padding: "3px 8px" }}
                        >
                          {lane.count > MAX_BATCH_UPGRADE
                            ? t("queue.batchUpgradeLimit", { max: MAX_BATCH_UPGRADE })
                            : t("queue.batchUpgrade", { n: lane.count })}
                        </button>
                      </div>
                    )}
                  </Link>
                ))}
              </div>
            </div>

            <div className="card">
              <div className="card-h">
                <div className="t">
                  <Ico name="folder" size={13} />
                  {t("byCategory.title")}
                </div>
                <div className="meta">{t("byCategory.meta", { total: stats.total })}</div>
              </div>
              <div className="card-b">
                {catEntries.map(([key, val]) => (
                  <Bar
                    key={key}
                    label={CATEGORY_LABEL[key as keyof typeof CATEGORY_LABEL] ?? key}
                    value={val}
                    total={stats.total}
                    color={CAT_COLORS[key] ?? "var(--ink-3)"}
                    badge={<CategoryPill value={key as never} />}
                  />
                ))}
              </div>
            </div>

            <div className="card">
              <div className="card-h">
                <div className="t">
                  <Ico name="split" size={13} />
                  {t("byTier.title")}
                </div>
                <div className="meta">{t("byTier.meta")}</div>
              </div>
              <div className="card-b">
                {tierEntries.map(([key, val]) => (
                  <Bar
                    key={key}
                    label={TIER_LABEL[key] ?? key}
                    value={val}
                    total={tierTotal || 1}
                    color={TIER_COLORS[key] ?? "var(--ink-3)"}
                    badge={<TierPill value={key} />}
                  />
                ))}
                {unassignedTier > 0 && (
                  <>
                    <div className="divider" />
                    <div style={{ fontSize: 11.5, color: "var(--ink-3)" }}>
                      {t("byTier.unassigned", { n: unassignedTier })}
                    </div>
                  </>
                )}
              </div>
            </div>

            <div className="card" style={{ gridColumn: "1 / span 2" }}>
              <div className="card-h">
                <div className="t">
                  <Ico name="recheck" size={13} />
                  {t("recent.title")}
                </div>
                <div className="meta" style={{ display: "flex", gap: 8 }}>
                  <span>{t("recent.meta", { n: recent.length })} · {t("worktray.unreviewed")} {unrevPct}%</span>
                  <Link to="/cases" className="btn sm ghost">
                    {t("recent.viewAll")} <Ico name="arrow-r" size={10} />
                  </Link>
                </div>
              </div>
              <div style={{ overflow: "auto" }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th style={{ width: 38 }}><span className="sr-only">{t("recent.th.indicator")}</span></th>
                      <th>{t("recent.th.caseDir")}</th>
                      <th style={{ width: 110 }}>{t("recent.th.customer")}</th>
                      <th style={{ width: 110 }}>{t("recent.th.category")}</th>
                      <th style={{ width: 110 }}>{t("recent.th.template")}</th>
                      <th style={{ width: 110 }}>{t("recent.th.review")}</th>
                      <th style={{ width: 110 }}>{t("recent.th.source")}</th>
                      <th style={{ width: 130 }}>{t("recent.th.changedAt")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {recent.map((c) => {
                      const overridden = !!c.manual_category || !!c.manual_template_tier;
                      return (
                        <tr key={c.id} className={overridden ? "row-manual" : "row-auto"}>
                          <td><Ico name={overridden ? "edit" : "scan"} size={13} /></td>
                          <td>
                            <Link to={`/cases/${c.id}`} style={{ color: "var(--ink-1)" }}>
                              <span className="path" title={c.abs_path}>
                                {c.abs_path.split("/").slice(-3).join(" / ")}
                              </span>
                            </Link>
                          </td>
                          <td>{c.customer_canonical ?? c.customer_raw ?? t("recent.noCustomer")}</td>
                          <td><CategoryPill value={c.category} /></td>
                          <td><TierPill value={c.template_tier} /></td>
                          <td><ReviewPill status={c.review_status} /></td>
                          <td>{overridden ? t("recent.sourceManual") : t("recent.sourceAuto")}</td>
                          <td><span className="num">{formatTime(c.last_modified)}</span></td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}

        {/* SECTION D: 01–04 SWISS FULL-RULE BILINGUAL DIRECTORY */}
        <section className="ll-swiss-index ll-reveal" data-ll-reveal>
          <Link to="/tools?tool=single-area-adjustment" className="ll-index-row">
            <div className="ll-index-meta">
              <span>01</span>
              <span className="ll-index-arrow" aria-hidden="true">∨</span>
            </div>
            <div className="ll-index-pair">
              <span className="ll-index-en">{t("exhibition.directory.d1En")}</span>
              <span className="ll-index-cn">{t("exhibition.directory.d1Cn")}</span>
            </div>
          </Link>
          <Link to="/tools?tool=prevsim" className="ll-index-row">
            <div className="ll-index-meta">
              <span>02</span>
              <span className="ll-index-arrow" aria-hidden="true">∨</span>
            </div>
            <div className="ll-index-pair">
              <span className="ll-index-en">{t("exhibition.directory.d2En")}</span>
              <span className="ll-index-cn">{t("exhibition.directory.d2Cn")}</span>
            </div>
          </Link>
          <Link to="/cases" className="ll-index-row">
            <div className="ll-index-meta">
              <span>03</span>
              <span className="ll-index-arrow" aria-hidden="true">∨</span>
            </div>
            <div className="ll-index-pair">
              <span className="ll-index-en">{t("exhibition.directory.d3En")}</span>
              <span className="ll-index-cn">{t("exhibition.directory.d3Cn")}</span>
            </div>
          </Link>
          <Link to="/quality" className="ll-index-row">
            <div className="ll-index-meta">
              <span>04</span>
              <span className="ll-index-arrow" aria-hidden="true">∨</span>
            </div>
            <div className="ll-index-pair">
              <span className="ll-index-en">{t("exhibition.directory.d4En")}</span>
              <span className="ll-index-cn">{t("exhibition.directory.d4Cn")}</span>
            </div>
          </Link>
        </section>
      </div>
    </div>
  );
}
