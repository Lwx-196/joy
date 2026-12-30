import { useEffect, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Ico } from "./atoms";

export interface BeforeAfterCompareProps {
  beforeUrl: string;
  afterUrl: string;
  beforeLabel: string;
  afterLabel: string;
  downloadFilename?: string;
  labels: {
    sliderMode: string;
    sideBySideMode: string;
    zoom: string;
    download: string;
    close: string;
    resetZoom: string;
    sliderAria: string;
  };
}

export function BeforeAfterCompare({
  beforeUrl,
  afterUrl,
  beforeLabel,
  afterLabel,
  downloadFilename,
  labels,
}: BeforeAfterCompareProps) {
  const [mode, setMode] = useState<"slider" | "split">("slider");
  const [splitPct, setSplitPct] = useState(50);
  const [dragging, setDragging] = useState(false);
  const [lightboxOpen, setLightboxOpen] = useState(false);
  const [zoom, setZoom] = useState(1);

  const updateFromPointer = (e: ReactPointerEvent<HTMLElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (rect.width <= 0) return;
    const pct = Math.max(2, Math.min(98, ((e.clientX - rect.left) / rect.width) * 100));
    setSplitPct(Math.round(pct * 10) / 10);
  };

  useEffect(() => {
    if (!lightboxOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setLightboxOpen(false);
      } else if (e.key === "+" || e.key === "=") {
        setZoom((z) => Math.min(4, Math.round(z * 1.25 * 100) / 100));
      } else if (e.key === "-") {
        setZoom((z) => Math.max(1, Math.round((z / 1.25) * 100) / 100));
      } else if (e.key === "0") {
        setZoom(1);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightboxOpen]);

  const renderSliderStage = (inLightbox: boolean) => (
    <div
      className={`ba-slider-stage${inLightbox ? " in-lightbox" : ""}`}
      data-testid={inLightbox ? "ba-lightbox-slider" : "ba-compare-slider"}
      onPointerDown={(e) => {
        if ((e.target as HTMLElement).tagName === "INPUT") return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        setDragging(true);
        updateFromPointer(e);
      }}
      onPointerMove={(e) => {
        if (!dragging) return;
        updateFromPointer(e);
      }}
      onPointerUp={(e) => {
        if (dragging) {
          if (e.currentTarget.hasPointerCapture(e.pointerId)) {
            e.currentTarget.releasePointerCapture(e.pointerId);
          }
          setDragging(false);
        }
      }}
      onPointerCancel={() => setDragging(false)}
      onWheel={
        inLightbox
          ? (e) => {
              e.preventDefault();
              setZoom((z) => {
                const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
                return Math.max(1, Math.min(4, Math.round(z * factor * 100) / 100));
              });
            }
          : undefined
      }
    >
      <div
        className="ba-slider-inner"
        style={inLightbox ? { transform: `scale(${zoom})`, transformOrigin: "center center" } : undefined}
      >
        <img className="ba-img ba-img-after" src={afterUrl} alt={afterLabel} draggable={false} />
        <img
          className="ba-img ba-img-before"
          src={beforeUrl}
          alt={beforeLabel}
          draggable={false}
          style={{ clipPath: `inset(0 ${100 - splitPct}% 0 0)` }}
        />
      </div>
      <div className="ba-divider" style={{ left: `${splitPct}%` }} aria-hidden="true">
        <span className="ba-handle">⇆</span>
      </div>
      <span className="ba-pill ba-pill-left">{beforeLabel}</span>
      <span className="ba-pill ba-pill-right">{afterLabel}</span>
      <input
        type="range"
        min={2}
        max={98}
        step={1}
        value={Math.round(splitPct)}
        aria-label={labels.sliderAria}
        className="ba-range-input"
        onChange={(e) => setSplitPct(Number(e.target.value))}
      />
    </div>
  );

  return (
    <div className="ba-compare-box" data-testid="ba-compare-box">
      <div className="ba-toolbar">
        <div className="ba-mode-tabs">
          <button
            type="button"
            className={`btn sm${mode === "slider" ? " primary" : " ghost"}`}
            data-testid="ba-mode-slider"
            onClick={() => setMode("slider")}
          >
            {labels.sliderMode}
          </button>
          <button
            type="button"
            className={`btn sm${mode === "split" ? " primary" : " ghost"}`}
            data-testid="ba-mode-split"
            onClick={() => setMode("split")}
          >
            {labels.sideBySideMode}
          </button>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          <button
            type="button"
            className="btn sm"
            data-testid="ba-zoom-btn"
            onClick={() => {
              setZoom(1);
              setLightboxOpen(true);
            }}
          >
            <Ico name="eye" size={11} />
            <span>{labels.zoom}</span>
          </button>
          <a
            href={afterUrl}
            download={downloadFilename || "ai-result.jpg"}
            className="btn sm"
            data-testid="ba-download-btn"
          >
            <Ico name="download" size={11} />
            <span>{labels.download}</span>
          </a>
        </div>
      </div>

      {mode === "slider" ? (
        renderSliderStage(false)
      ) : (
        <div className="ba-side-by-side" data-testid="ba-compare-side-by-side">
          <figure className="ba-side-tile">
            <img src={beforeUrl} alt={beforeLabel} />
            <figcaption>{beforeLabel}</figcaption>
          </figure>
          <figure className="ba-side-tile">
            <img src={afterUrl} alt={afterLabel} />
            <figcaption>{afterLabel}</figcaption>
          </figure>
        </div>
      )}

      {lightboxOpen && (
        <div
          className="ba-lightbox-backdrop"
          role="dialog"
          aria-modal="true"
          data-testid="ba-lightbox"
        >
          <button
            type="button"
            className="ba-lightbox-dismiss"
            aria-label={labels.close}
            onClick={() => setLightboxOpen(false)}
          />
          <div className="ba-lightbox-panel">
            <div className="ba-lightbox-header">
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => setZoom((z) => Math.max(1, Math.round((z / 1.25) * 100) / 100))}
                >
                  −
                </button>
                <span style={{ fontFamily: "var(--mono)", fontSize: 12, color: "#fff", minWidth: 44, textAlign: "center" }}>
                  {Math.round(zoom * 100)}%
                </span>
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => setZoom((z) => Math.min(4, Math.round(z * 1.25 * 100) / 100))}
                >
                  +
                </button>
                <button type="button" className="btn sm" onClick={() => setZoom(1)}>
                  {labels.resetZoom}
                </button>
              </div>
              <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                <a
                  href={afterUrl}
                  download={downloadFilename || "ai-result.jpg"}
                  className="btn sm"
                >
                  <Ico name="download" size={11} />
                  <span>{labels.download}</span>
                </a>
                <button
                  type="button"
                  className="btn sm primary"
                  data-testid="ba-lightbox-close"
                  onClick={() => setLightboxOpen(false)}
                >
                  {labels.close}
                </button>
              </div>
            </div>
            {renderSliderStage(true)}
          </div>
        </div>
      )}
    </div>
  );
}
