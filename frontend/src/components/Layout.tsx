import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import {
  activateBrandLogoHistory,
  BRAND_LABEL,
  deleteBrandLogo,
  deleteBrandLogoHistory,
  fetchBrandLogos,
  fetchStats,
  uploadBrandLogo,
  type BrandLogoHistoryItem,
  type Stats,
} from "../api";
import { useBrandSelector, VALID_BRANDS, type BrandSelection } from "../lib/brand-context";
import { LANLANLI_ASSETS } from "../lib/lanlanli-modules";
import { Ico } from "./atoms";
import { HotkeyHelp } from "./HotkeyHelp";

const CHORD_TIMEOUT_MS = 1500;

const CHORD_ROUTES: Record<string, string> = {
  d: "/",
  t: "/tools",
  c: "/cases",
  i: "/images",
  b: "/source-blockers",
  q: "/quality",
  u: "/customers",
  v: "/dict",
};

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT") return true;
  if (target.isContentEditable) return true;
  return false;
}

type HairlineIconKey = "circle" | "case" | "layers";

interface TopNavItemDef {
  key: string;
  num: string;
  to: string;
  end?: boolean;
  label: string;
  en: string;
  icon: HairlineIconKey;
  matchPrefixes?: string[];
}

function HairlineNavIcon({ name }: { name: HairlineIconKey }) {
  switch (name) {
    case "circle":
      return (
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.25" aria-hidden="true">
          <circle cx="12" cy="12" r="8.5" />
        </svg>
      );
    case "case":
      return (
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.25" aria-hidden="true">
          <rect x="4" y="7" width="16" height="12" />
          <path d="M9 7V5a3 3 0 0 1 6 0v2" />
        </svg>
      );
    case "layers":
      return (
        <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.25" aria-hidden="true">
          <rect x="4" y="5" width="11" height="10" />
          <rect x="9" y="9" width="11" height="10" />
        </svg>
      );
  }
}

export default function Layout() {
  const { t } = useTranslation("common");
  const navigate = useNavigate();
  const location = useLocation();
  const [stats, setStats] = useState<Stats | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);

  const locationKey = `${location.pathname}${location.search}`;
  const urlQ = location.pathname === "/cases" ? new URLSearchParams(location.search).get("q") ?? "" : null;
  const [searchDraft, setSearchDraft] = useState<{ key: string; value: string }>(() => ({
    key: locationKey,
    value: urlQ ?? "",
  }));
  const globalSearch =
    searchDraft.key === locationKey
      ? searchDraft.value
      : urlQ !== null
        ? urlQ
        : searchDraft.value;
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const chordPending = useRef<boolean>(false);
  const chordTimer = useRef<number | null>(null);

  useEffect(() => {
    fetchStats().then(setStats).catch(() => {});
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
        return;
      }
      if (isEditableTarget(e.target)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;

      if (e.key === "?" && !chordPending.current) {
        e.preventDefault();
        setHelpOpen(true);
        return;
      }

      if (chordPending.current) {
        const route = CHORD_ROUTES[e.key.toLowerCase()];
        chordPending.current = false;
        if (chordTimer.current !== null) {
          window.clearTimeout(chordTimer.current);
          chordTimer.current = null;
        }
        if (route) {
          e.preventDefault();
          navigate(route);
        }
        return;
      }

      if (e.key === "g" && !e.shiftKey) {
        chordPending.current = true;
        chordTimer.current = window.setTimeout(() => {
          chordPending.current = false;
          chordTimer.current = null;
        }, CHORD_TIMEOUT_MS);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      if (chordTimer.current !== null) {
        window.clearTimeout(chordTimer.current);
        chordTimer.current = null;
      }
    };
  }, [navigate]);

  const topNavItems: TopNavItemDef[] = useMemo(
    () => [
      { key: "overview", num: "01", to: "/", end: true, label: t("nav.overview"), en: t("navEn.overview"), icon: "circle" },
      { key: "tools", num: "02", to: "/tools", label: t("nav.tools"), en: t("navEn.tools"), icon: "case", matchPrefixes: ["/tools"] },
      {
        key: "cases",
        num: "03",
        to: "/cases",
        label: t("nav.cases"),
        en: t("navEn.cases"),
        icon: "layers",
        matchPrefixes: [
          "/cases",
          "/images",
          "/source-blockers",
          "/case-groups",
          "/quality",
          "/evaluations",
          "/customers",
          "/dict",
        ],
      },
    ],
    [t]
  );

  const activeSubnav = useMemo(() => {
    const p = location.pathname;
    const inCaseLibraryWorkspace =
      p === "/cases" ||
      p.startsWith("/images") ||
      p.startsWith("/source-blockers") ||
      p.startsWith("/case-groups") ||
      p.startsWith("/quality") ||
      p.startsWith("/evaluations") ||
      p === "/customers" ||
      p.startsWith("/dict");
    if (!inCaseLibraryWorkspace) return null;
    return [
      { key: "cases", to: "/cases", label: t("nav.casesList"), ico: "folder" as const, isActive: p === "/cases" },
      {
        key: "images",
        to: "/images",
        label: t("nav.images"),
        ico: "image" as const,
        isActive: p.startsWith("/images") || p.startsWith("/source-blockers"),
      },
      { key: "quality", to: "/quality", label: t("nav.quality"), ico: "eye" as const, isActive: p.startsWith("/quality") },
      {
        key: "customers",
        to: "/customers",
        label: t("nav.customers"),
        ico: "users" as const,
        isActive: p === "/customers" || p.startsWith("/dict"),
      },
    ];
  }, [location.pathname, t]);

  const counts: Record<string, number | undefined> = {
    cases: stats?.total,
  };

  const isNavItemActive = (item: TopNavItemDef): boolean => {
    if (item.end) return location.pathname === "/" || location.pathname === "";
    if (item.matchPrefixes) {
      return item.matchPrefixes.some((prefix) => location.pathname === prefix || location.pathname.startsWith(`${prefix}/`));
    }
    return location.pathname === item.to || location.pathname.startsWith(`${item.to}/`);
  };

  return (
    <div className="ll-app-shell">
      <a href="#main-content" className="skip-link">{t("skipLink")}</a>

      <header className="ll-header" data-testid="context-topbar">
        <div className="ll-header-left">
          <NavLink to="/" className="ll-wordmark-link" title={t("brand.title")}>
            <span className="ll-wordmark-stack">
              {/* Custom Split-Stroke Geometric Wordmark for VISURA® (观相美学) */}
              <svg className="ll-brand-svg" viewBox="0 0 168 28" width="122" height="20" fill="none" aria-hidden="true">
                {/* V */}
                <path d="M2 3L10.5 21L19 3" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* I */}
                <path d="M29 3V21" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* S */}
                <path d="M53.5 6.5C53.5 4.2 51.2 3 47 3H44C40.6 3 39 4.8 39 7.4C39 10.1 41.2 11.4 46.5 11.8L48 12C53 12.5 54.8 14 54.8 16.8C54.8 19.6 52.3 21 48 21H44C40.5 21 38.8 19.5 38.8 17.2" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* U (architectural split stroke) */}
                <path d="M65 3V15.5C65 19.2 67.8 21 71.8 21H75.5M82 3V16.5" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* R (architectural detached bowl) */}
                <path d="M92 3V21M96.5 3H103C106.8 3 109 5.2 109 8.2C109 11.2 106.8 13 103 13H96.5M102.5 13L109 21" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* A (floating crossbar) */}
                <path d="M118 21L127 3L136 21M123.2 15.5H130.8" stroke="currentColor" strokeWidth="2.1" strokeLinecap="square" />
                {/* ® Circle Mark */}
                <circle cx="153" cy="17.5" r="7" stroke="currentColor" strokeWidth="1.55" />
                <text x="153" y="21" textAnchor="middle" fontFamily="Inter, sans-serif" fontSize="9" fontWeight="600" fill="currentColor">R</text>
              </svg>
              <span className="ll-header-sub">{t("brand.phase")}</span>
            </span>
          </NavLink>
        </div>

        <nav className="ll-top-nav" aria-label="Primary navigation" data-testid="app-topnav">
          {topNavItems.map((item) => {
            const active = isNavItemActive(item);
            const countVal = counts[item.key];
            return (
              <NavLink
                key={item.key}
                to={item.to}
                end={item.end}
                data-testid={`sidebar-nav-${item.key}`}
                className={`ll-top-tab${active ? " active" : ""}`}
              >
                <HairlineNavIcon name={item.icon} />
                <span className="ll-tab-label">
                  <span className="ll-tab-label-row">
                    <strong>{item.num} {item.label}</strong>
                    {typeof countVal === "number" && (
                      <span className="ll-tab-count">{countVal}</span>
                    )}
                  </span>
                  <small>{item.en}</small>
                </span>
              </NavLink>
            );
          })}
        </nav>

        <div className="ll-header-right">
          <form
            className="ll-header-search"
            role="search"
            onSubmit={(e) => {
              e.preventDefault();
              const q = globalSearch.trim();
              navigate(q ? `/cases?q=${encodeURIComponent(q)}` : "/cases");
            }}
          >
            <Ico name="search" size={12} />
            <input
              ref={searchInputRef}
              value={globalSearch}
              onChange={(e) => setSearchDraft({ key: locationKey, value: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.currentTarget.blur();
                }
              }}
              aria-label={t("search.aria")}
              placeholder={t("search.placeholder")}
              data-testid="global-search-input"
            />
            <kbd>⌘K</kbd>
          </form>

          <LanguageSelector />

          <button
            type="button"
            className="ll-header-sq-btn"
            title={t("sidebar.hotkeys")}
            aria-label={t("sidebar.hotkeys")}
            onClick={() => setHelpOpen(true)}
          >
            <Ico name="help" size={13} />
          </button>

          <BrandHeaderControl />
        </div>
      </header>

      {activeSubnav && (
        <nav className="section-subnav" aria-label="Section views" data-testid="section-subnav">
          {activeSubnav.map((tab) => (
            <Link
              key={tab.to}
              to={tab.to}
              data-testid={`subnav-${tab.key}`}
              aria-current={tab.isActive ? "page" : undefined}
              className={`section-subnav-tab${tab.isActive ? " active" : ""}`}
            >
              <Ico name={tab.ico} size={13} />
              <span>{tab.label}</span>
            </Link>
          ))}
        </nav>
      )}

      <main className="app-main" id="main-content" tabIndex={-1}>
        <div key={location.pathname} className="ll-route-view">
          <Suspense fallback={<RouteFallback />}>
            <Outlet />
          </Suspense>
        </div>
      </main>

      <HotkeyHelp open={helpOpen} onClose={() => setHelpOpen(false)} />
    </div>
  );
}

/** Language selector — switches i18n language; persists to localStorage via detector. */
function LanguageSelector() {
  const { i18n } = useTranslation();
  const current = (i18n.resolvedLanguage || i18n.language || "zh").startsWith("en") ? "en" : "zh";
  return (
    <select
      value={current}
      onChange={(e) => {
        void i18n.changeLanguage(e.target.value);
      }}
      aria-label="Language / 语言"
      className="ll-lang-select"
    >
      <option value="zh">中文</option>
      <option value="en">EN</option>
    </select>
  );
}

function readFileAsDataUrl(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("failed to read file"));
    reader.readAsDataURL(file);
  });
}

function formatLogoTime(iso: string): string {
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
}

/** Header Brand + Liquid Chrome Sculpture Avatar + Real Manual Logo Upload & History Popover. */
function BrandHeaderControl() {
  const { t } = useTranslation("common");
  const qc = useQueryClient();
  const { selectedBrand, setBrand } = useBrandSelector();
  const isBlank = selectedBrand === "";
  const [open, setOpen] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);
  const [busyHistoryId, setBusyHistoryId] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  const logosQ = useQuery({
    queryKey: ["brands", "logos"],
    queryFn: fetchBrandLogos,
    staleTime: 30_000,
  });

  const activeInfo = useMemo(
    () => (selectedBrand ? (logosQ.data ?? []).find((item) => item.brand === selectedBrand) ?? null : null),
    [logosQ.data, selectedBrand]
  );
  const historyItems = activeInfo?.history ?? [];

  const uploadMut = useMutation({
    mutationFn: async (file: File) => {
      if (!selectedBrand) throw new Error(t("brand.noneLogoHint"));
      const dataUrl = await readFileAsDataUrl(file);
      return uploadBrandLogo(selectedBrand, { filename: file.name, data_url: dataUrl });
    },
    onSuccess: (updated) => {
      setErrMsg(null);
      setStatusMsg(t("brand.logoUploaded", { brand: BRAND_LABEL[updated.brand] ?? updated.brand }));
      void qc.invalidateQueries({ queryKey: ["brands", "logos"] });
    },
    onError: (err) => {
      setStatusMsg(null);
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        (err instanceof Error ? err.message : "");
      setErrMsg(detail || t("brand.logoFailed"));
    },
  });

  const resetMut = useMutation({
    mutationFn: () => {
      if (!selectedBrand) return Promise.reject(new Error(t("brand.noneLogoHint")));
      return deleteBrandLogo(selectedBrand);
    },
    onSuccess: (updated) => {
      setErrMsg(null);
      setStatusMsg(updated.has_default_logo ? t("brand.logoResetDone") : t("brand.logoClearedDone"));
      void qc.invalidateQueries({ queryKey: ["brands", "logos"] });
    },
    onError: (err) => {
      setStatusMsg(null);
      setErrMsg(err instanceof Error ? err.message : t("brand.logoFailed"));
    },
  });

  const activateHistoryMut = useMutation({
    mutationFn: (item: BrandLogoHistoryItem) => {
      if (!selectedBrand) return Promise.reject(new Error(t("brand.noneLogoHint")));
      setBusyHistoryId(item.id);
      return activateBrandLogoHistory(selectedBrand, item.id).then((updated) => ({ updated, item }));
    },
    onSuccess: ({ item }) => {
      setErrMsg(null);
      setStatusMsg(t("brand.logoHistorySwitched", { name: item.filename }));
      void qc.invalidateQueries({ queryKey: ["brands", "logos"] });
    },
    onError: (err) => {
      setStatusMsg(null);
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        (err instanceof Error ? err.message : "");
      setErrMsg(detail || t("brand.logoFailed"));
    },
    onSettled: () => setBusyHistoryId(null),
  });

  const deleteHistoryMut = useMutation({
    mutationFn: (item: BrandLogoHistoryItem) => {
      if (!selectedBrand) return Promise.reject(new Error(t("brand.noneLogoHint")));
      setBusyHistoryId(item.id);
      return deleteBrandLogoHistory(selectedBrand, item.id).then((updated) => ({ updated, item }));
    },
    onSuccess: ({ item }) => {
      setErrMsg(null);
      setStatusMsg(t("brand.logoHistoryDeleted", { name: item.filename }));
      void qc.invalidateQueries({ queryKey: ["brands", "logos"] });
    },
    onError: (err) => {
      setStatusMsg(null);
      const detail =
        (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail ||
        (err instanceof Error ? err.message : "");
      setErrMsg(detail || t("brand.logoFailed"));
    },
    onSettled: () => setBusyHistoryId(null),
  });

  useEffect(() => {
    if (!open) return;
    const onDocClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDocClick);
    document.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onEsc);
    };
  }, [open]);

  const sourceBadge = isBlank
    ? { text: t("brand.logoSourceBlank"), bg: "var(--bg-2)", color: "var(--ink-3)", border: "var(--line)" }
    : activeInfo?.source === "custom"
      ? { text: t("brand.logoSourceCustom"), bg: "var(--ok-50)", color: "var(--ok)", border: "var(--ok-100)" }
      : activeInfo?.source === "default"
        ? { text: t("brand.logoSourceDefault"), bg: "var(--bg-2)", color: "var(--ink-2)", border: "var(--line)" }
        : { text: t("brand.logoSourceNone"), bg: "var(--amber-50)", color: "var(--amber-ink)", border: "var(--amber-200)" };

  return (
    <div className="ll-brand-anchor" ref={wrapRef}>
      <button
        type="button"
        className={`ll-brand-trigger${open ? " active" : ""}${isBlank ? " is-blank" : ""}`}
        data-testid="brand-logo-trigger"
        aria-expanded={open}
        aria-haspopup="dialog"
        title={isBlank ? t("brand.nonePopoverTitle") : `${BRAND_LABEL[selectedBrand] ?? selectedBrand} · ${t("brand.logoBtnTitle")}`}
        onClick={() => {
          setOpen((v) => !v);
          setStatusMsg(null);
          setErrMsg(null);
        }}
      >
        <span className="ll-avatar-chrome">
          <img
            src={!isBlank && activeInfo?.has_custom_logo && activeInfo.logo_url ? activeInfo.logo_url : LANLANLI_ASSETS.chromeSculpture}
            alt=""
            className={!isBlank && activeInfo?.has_custom_logo && activeInfo.logo_url ? "is-custom-logo" : undefined}
          />
        </span>
        {isBlank ? (
          <span className="ll-brand-blank-caret" aria-hidden="true">▾</span>
        ) : (
          <span className="ll-brand-trigger-text">
            <strong data-testid="header-brand-name">{BRAND_LABEL[selectedBrand] ?? selectedBrand}</strong>
            <small>
              {activeInfo?.has_custom_logo && <span className="ll-green-dot-sm" aria-hidden="true" />}
              <span>{t("brand.logoBtn")} ▾</span>
            </small>
          </span>
        )}
      </button>

      {open && (
        <div className="ll-brand-popover" role="dialog" data-testid="brand-logo-popover">
          <div className="ll-pop-head">
            <div>
              <div className="ll-mono-idx">BRAND IDENTITY</div>
              <strong style={{ fontSize: 13.5, color: "var(--ink-1)", display: "block", marginTop: 2 }}>
                {isBlank
                  ? t("brand.nonePopoverTitle")
                  : t("brand.logoPopoverTitle", { brand: BRAND_LABEL[selectedBrand] ?? selectedBrand })}
              </strong>
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <span
                className="badge"
                data-testid="brand-logo-source"
                style={{ background: sourceBadge.bg, color: sourceBadge.color, borderColor: sourceBadge.border }}
              >
                {sourceBadge.text}
              </span>
              <button
                type="button"
                className="ll-header-sq-btn"
                style={{ width: 24, height: 24 }}
                aria-label="Close"
                onClick={() => setOpen(false)}
              >
                <Ico name="x" size={12} />
              </button>
            </div>
          </div>

          <label className="ll-pop-select-row">
            <span>{t("brand.selectorLabel")}</span>
            <select
              value={selectedBrand}
              data-testid="brand-select-input"
              aria-label={t("brand.selectorLabel")}
              onChange={(e) => {
                setBrand(e.target.value as BrandSelection);
                setStatusMsg(null);
                setErrMsg(null);
              }}
            >
              <option value="">{t("brand.noneOption")}</option>
              {VALID_BRANDS.map((b) => (
                <option key={b} value={b}>
                  {BRAND_LABEL[b]}
                </option>
              ))}
            </select>
          </label>

          {isBlank ? (
            <div
              style={{
                fontSize: 11.5,
                color: "var(--ink-3)",
                lineHeight: 1.55,
                background: "#F3F3F3",
                border: "1px solid var(--line-3)",
                padding: "12px 11px",
              }}
              data-testid="brand-blank-notice"
            >
              {t("brand.noneLogoHint")}
            </div>
          ) : (
            <>
              <div className="brand-logo-preview" style={{ borderRadius: 0 }}>
                {activeInfo?.logo_url ? (
                  <img src={activeInfo.logo_url} alt={`${BRAND_LABEL[selectedBrand]} logo`} data-testid="brand-logo-preview-img" />
                ) : (
                  <span style={{ fontSize: 11.5, color: "var(--ink-3)", textAlign: "center", padding: "0 10px" }}>
                    {t("brand.logoEmpty")}
                  </span>
                )}
              </div>

              <div style={{ fontSize: 11, color: "var(--ink-3)", lineHeight: 1.5, background: "#F3F3F3", border: "1px solid var(--line-3)", padding: "8px 10px" }}>
                {t("brand.logoHint")}
              </div>

              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <label className={`btn sm primary${uploadMut.isPending ? " disabled" : ""}`}>
                  <Ico name="plus" size={11} />
                  <span>{uploadMut.isPending ? t("brand.logoUploading") : t("brand.logoUpload")}</span>
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp"
                    style={{ display: "none" }}
                    data-testid="brand-logo-input"
                    disabled={uploadMut.isPending}
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      e.target.value = "";
                      if (file) uploadMut.mutate(file);
                    }}
                  />
                </label>
                {activeInfo?.has_custom_logo && (
                  <button
                    type="button"
                    className="btn sm ghost"
                    data-testid="brand-logo-reset"
                    disabled={resetMut.isPending}
                    onClick={() => resetMut.mutate()}
                  >
                    <Ico name="refresh" size={11} />
                    <span>{activeInfo.has_default_logo ? t("brand.logoReset") : t("brand.logoClearCurrent")}</span>
                  </button>
                )}
              </div>

              <div className="ll-logo-hist-section" data-testid="brand-logo-history">
                <div className="ll-logo-hist-head">
                  <span>{t("brand.logoHistoryTitle")}</span>
                  <span className="ll-logo-hist-count">{historyItems.length}</span>
                </div>
                {historyItems.length === 0 ? (
                  <div className="ll-logo-hist-empty" data-testid="brand-logo-history-empty">
                    {t("brand.logoHistoryEmpty")}
                  </div>
                ) : (
                  <div className="ll-logo-hist-list">
                    {historyItems.map((item) => {
                      const itemBusy = busyHistoryId === item.id;
                      return (
                        <div
                          key={item.id}
                          className={`ll-logo-hist-item${item.is_active ? " is-active" : ""}`}
                          data-testid="brand-logo-history-item"
                          data-logo-id={item.id}
                        >
                          <div className="ll-logo-hist-thumb">
                            <img src={item.logo_url} alt={item.filename} />
                          </div>
                          <div className="ll-logo-hist-meta">
                            <div className="ll-logo-hist-name-row">
                              <span className="ll-logo-hist-name" title={item.filename}>
                                {item.filename}
                              </span>
                              {item.is_active && (
                                <span className="ll-logo-hist-active-tag" data-testid="brand-logo-history-active-tag">
                                  <span className="ll-green-dot-sm" aria-hidden="true" />
                                  {t("brand.logoHistoryActive")}
                                </span>
                              )}
                            </div>
                            <span className="ll-logo-hist-time">{formatLogoTime(item.uploaded_at)}</span>
                          </div>
                          <div className="ll-logo-hist-actions">
                            {!item.is_active && (
                              <button
                                type="button"
                                className="ll-logo-hist-btn"
                                data-testid="brand-logo-history-use"
                                disabled={itemBusy || activateHistoryMut.isPending || deleteHistoryMut.isPending}
                                onClick={() => activateHistoryMut.mutate(item)}
                              >
                                {t("brand.logoHistoryUse")}
                              </button>
                            )}
                            <button
                              type="button"
                              className="ll-logo-hist-del"
                              data-testid="brand-logo-history-delete"
                              title={t("brand.logoHistoryDeleteTitle", { name: item.filename })}
                              aria-label={t("brand.logoHistoryDeleteTitle", { name: item.filename })}
                              disabled={itemBusy || activateHistoryMut.isPending || deleteHistoryMut.isPending}
                              onClick={() => deleteHistoryMut.mutate(item)}
                            >
                              {t("brand.logoHistoryDelete")}
                            </button>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            </>
          )}

          {statusMsg && (
            <div style={{ fontSize: 11.5, color: "var(--ok)" }} data-testid="brand-logo-status">
              {statusMsg}
            </div>
          )}
          {errMsg && (
            <div style={{ fontSize: 11.5, color: "var(--err)" }} role="alert">
              {errMsg}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/** Suspense fallback for lazy-loaded route chunks. */
function RouteFallback() {
  const { t } = useTranslation("common");
  return (
    <div role="status" aria-live="polite" className="route-fallback">
      {t("common.loading")}
    </div>
  );
}
