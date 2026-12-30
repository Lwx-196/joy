/**
 * Global brand selection — drives all v3 upgrade and render mutations.
 *
 * Persisted to localStorage so the user doesn't have to re-pick on every reload.
 * Single source of truth: hooks read context.brand, not localStorage directly.
 *
 * Allowed values are the keys of case-layout-board's BRANDS dict (fumei / shimei).
 * Adding a brand at the skill layer is sufficient; this layer only validates the
 * subset the topbar exposes.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import type { Brand } from "../api";

const STORAGE_KEY = "case-workbench:brand";
const DEFAULT_BRAND: Brand = "fumei";
const EMPTY_BRAND_TOKEN = "__none__";
const VALID_BRANDS: readonly Brand[] = ["fumei", "shimei"] as const;

export type BrandSelection = Brand | "";

function parseStoredBrand(raw: string | null): BrandSelection {
  if (raw === EMPTY_BRAND_TOKEN) return "";
  if (raw && (VALID_BRANDS as readonly string[]).includes(raw)) {
    return raw as Brand;
  }
  return DEFAULT_BRAND;
}

function readStoredBrand(): BrandSelection {
  try {
    return parseStoredBrand(localStorage.getItem(STORAGE_KEY));
  } catch {
    /* private mode / quota — fall through to default */
  }
  return DEFAULT_BRAND;
}

interface BrandContextValue {
  /** Safe non-empty brand for backend render/upgrade endpoints that require a valid brand key. */
  brand: Brand;
  /** Exact user selection in topbar ("" means blank / no brand name displayed). */
  selectedBrand: BrandSelection;
  setBrand: (next: BrandSelection) => void;
}

const BrandContext = createContext<BrandContextValue | null>(null);

export function BrandProvider({ children }: { children: ReactNode }) {
  const [selectedBrand, setSelectedBrandState] = useState<BrandSelection>(() => readStoredBrand());

  const setBrand = useCallback((next: BrandSelection) => {
    if (next !== "" && !(VALID_BRANDS as readonly string[]).includes(next)) return;
    setSelectedBrandState(next);
    try {
      localStorage.setItem(STORAGE_KEY, next === "" ? EMPTY_BRAND_TOKEN : next);
    } catch {
      /* ignore */
    }
  }, []);

  // Sync across tabs: another tab editing localStorage updates this one too.
  useEffect(() => {
    const onStorage = (e: StorageEvent) => {
      if (e.key !== STORAGE_KEY) return;
      setSelectedBrandState(parseStoredBrand(e.newValue));
    };
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const brand: Brand = selectedBrand || DEFAULT_BRAND;
  const value = useMemo<BrandContextValue>(
    () => ({ brand, selectedBrand, setBrand }),
    [brand, selectedBrand, setBrand]
  );
  return <BrandContext.Provider value={value}>{children}</BrandContext.Provider>;
}

/** Read the effective non-empty brand (falls back to default when UI brand is blank). */
export function useBrand(): Brand {
  const ctx = useContext(BrandContext);
  if (!ctx) throw new Error("useBrand must be used inside <BrandProvider>");
  return ctx.brand;
}

/** Read the exact UI brand selection, including "" when left blank. */
export function useSelectedBrand(): BrandSelection {
  const ctx = useContext(BrandContext);
  if (!ctx) throw new Error("useSelectedBrand must be used inside <BrandProvider>");
  return ctx.selectedBrand;
}

/** Read+set brand. Use this in the topbar selector. */
export function useBrandSelector(): BrandContextValue {
  const ctx = useContext(BrandContext);
  if (!ctx) throw new Error("useBrandSelector must be used inside <BrandProvider>");
  return ctx;
}

export { VALID_BRANDS };
