import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "./Button";
import {
  OnlineCatalog,
  type OnlineQuantsResult,
  type OnlineSearchResult,
} from "./OnlineCatalog";

export type Model = {
  id: string;
  name: string;
  installed: boolean | null;
  category?: string;
  categories?: string[];
  tier?: string;
  installed_id?: string;
  description?: string;
  size?: string;
  size_gb?: number;
  memory?: string;
  memory_gb?: number;
  vision?: boolean | null;
  thinking?: boolean;
  uncensored?: boolean;
  tags?: string[];
};

type SortMode = "default" | "size_asc" | "size_desc" | "name";

const SORT_OPTIONS: { value: SortMode; label: string }[] = [
  { value: "default", label: "По умолчанию" },
  { value: "size_asc", label: "Сначала лёгкие" },
  { value: "size_desc", label: "Сначала крупные" },
  { value: "name", label: "По названию" },
];

const UNCENSORED_STORAGE_KEY = "kernel.showUncensoredModels";
const ALL_CATEGORY = "__all__";
const INSTALLED_CATEGORY = "__installed__";
const UNCENSORED_CATEGORY = "Без цензуры";

const BASE_CATEGORIES = ["Общие", "Лёгкие", "Мощные", "Для кода"];

function readUncensoredPref(): boolean {
  try {
    return localStorage.getItem(UNCENSORED_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function writeUncensoredPref(value: boolean) {
  try {
    localStorage.setItem(UNCENSORED_STORAGE_KEY, value ? "1" : "0");
  } catch {
    // Ignore storage errors (private mode / restricted WebView).
  }
}

function normalizeCategory(value: string): string {
  const key = value.trim().toLocaleLowerCase();
  if (key === "лёгкая" || key === "легкая" || key === "лёгкие" || key === "легкие") {
    return "Лёгкие";
  }
  if (key === "мощная" || key === "мощные") {
    return "Мощные";
  }
  if (key === "общая" || key === "общие") {
    return "Общие";
  }
  if (key === "для кода") {
    return "Для кода";
  }
  return value.trim();
}

function modelCategories(m: Model): string[] {
  const list =
    m.categories && m.categories.length
      ? m.categories
      : m.category
        ? [m.category]
        : [];
  const result = new Set<string>();
  for (const item of list) {
    if (!item) continue;
    result.add(normalizeCategory(item));
  }
  if (m.uncensored) result.add(UNCENSORED_CATEGORY);
  return Array.from(result);
}

function modelSizeValue(m: Model): number {
  if (typeof m.size_gb === "number" && Number.isFinite(m.size_gb)) {
    return m.size_gb;
  }
  const match = String(m.size || "")
    .replace(",", ".")
    .match(/[\d.]+/);
  return match ? Number.parseFloat(match[0]) || 0 : Number.MAX_SAFE_INTEGER;
}

type Props = {
  models: Model[];
  pending: string | null;
  tr: (text: string, vars?: Record<string, string>) => string;
  action: (m: Model) => void;
  cancel: (id: string) => void;
  searchOnline?: (
    query: string,
    category: string,
    includeUncensored: boolean,
  ) => Promise<OnlineSearchResult>;
  loadQuants?: (repoId: string) => Promise<OnlineQuantsResult>;
  installOnline?: (pullId: string) => void;
};

export function ModelGrid({
  models,
  pending,
  tr,
  action,
  cancel,
  searchOnline,
  loadQuants,
  installOnline,
}: Props) {
  const [mode, setMode] = useState<"local" | "online">("local");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState(ALL_CATEGORY);
  const [onlyVision, setOnlyVision] = useState(false);
  const [onlyThinking, setOnlyThinking] = useState(false);
  const [showUncensored, setShowUncensored] = useState(readUncensoredPref);
  const [sort, setSort] = useState<SortMode>("default");
  const [sortOpen, setSortOpen] = useState(false);
  const sortRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!sortOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (sortRef.current && !sortRef.current.contains(event.target as Node)) {
        setSortOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSortOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [sortOpen]);

  const hasUncensored = useMemo(
    () => models.some((m) => m.uncensored),
    [models],
  );
  const hasVision = useMemo(
    () => models.some((m) => m.vision === true),
    [models],
  );
  const hasThinking = useMemo(
    () => models.some((m) => m.thinking === true),
    [models],
  );

  const visiblePool = useMemo(
    () => (showUncensored ? models : models.filter((m) => !m.uncensored)),
    [models, showUncensored],
  );

  const categories = useMemo(() => {
    const found = new Set<string>(BASE_CATEGORIES);
    for (const m of visiblePool) {
      for (const c of modelCategories(m)) {
        if (c === UNCENSORED_CATEGORY && !showUncensored) continue;
        if (c === "Установлена") continue;
        found.add(c);
      }
    }
    return Array.from(found);
  }, [visiblePool, showUncensored]);

  const filtered = useMemo(() => {
    const q = query.trim().toLocaleLowerCase();
    const list = visiblePool.filter((m) => {
      if (category === INSTALLED_CATEGORY && m.installed !== true) return false;
      if (
        category !== ALL_CATEGORY &&
        category !== INSTALLED_CATEGORY &&
        !modelCategories(m).includes(category)
      ) {
        return false;
      }
      if (onlyVision && !m.vision) return false;
      if (onlyThinking && !m.thinking) return false;
      if (!q) return true;
      const haystack = [
        m.name,
        m.id,
        m.description,
        m.tier,
        ...modelCategories(m),
        ...(m.tags || []),
      ]
        .filter(Boolean)
        .join(" ")
        .toLocaleLowerCase();
      return haystack.includes(q);
    });

    if (sort === "size_asc") {
      return [...list].sort((a, b) => modelSizeValue(a) - modelSizeValue(b));
    }
    if (sort === "size_desc") {
      return [...list].sort((a, b) => modelSizeValue(b) - modelSizeValue(a));
    }
    if (sort === "name") {
      return [...list].sort((a, b) => a.name.localeCompare(b.name));
    }
    return list;
  }, [visiblePool, category, onlyVision, onlyThinking, query, sort]);

  const activeSortLabel =
    SORT_OPTIONS.find((opt) => opt.value === sort)?.label || "По умолчанию";

  const toggleUncensored = () => {
    const next = !showUncensored;
    setShowUncensored(next);
    writeUncensoredPref(next);
    if (!next && category === UNCENSORED_CATEGORY) {
      setCategory(ALL_CATEGORY);
    }
  };

  const resetFilters = () => {
    setQuery("");
    setCategory(ALL_CATEGORY);
    setOnlyVision(false);
    setOnlyThinking(false);
    setSort("default");
    setSortOpen(false);
  };

  const canSearchOnline = Boolean(searchOnline && loadQuants && installOnline);

  return (
    <>
      {canSearchOnline && (
        <div className="model-mode-switch" role="tablist" aria-label={tr("Источник моделей")}>
          <Button
            type="button"
            className={`model-mode-btn${mode === "local" ? " active" : ""}`}
            aria-pressed={mode === "local"}
            onClick={() => setMode("local")}
          >
            {tr("Каталог")}
          </Button>
          <Button
            type="button"
            className={`model-mode-btn${mode === "online" ? " active" : ""}`}
            aria-pressed={mode === "online"}
            onClick={() => setMode("online")}
          >
            {tr("Живой поиск (Hugging Face)")}
          </Button>
        </div>
      )}

      {mode === "online" && canSearchOnline ? (
        <OnlineCatalog
          pending={pending}
          tr={tr}
          searchOnline={searchOnline!}
          loadQuants={loadQuants!}
          onInstall={installOnline!}
        />
      ) : (
        <>
          <div className="model-catalog-controls">
        <div className="model-search-row">
          <input
            type="search"
            className="model-search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={tr("Поиск по названию, описанию или тегам...")}
            aria-label={tr("Поиск моделей")}
          />

          <div className="model-sort-wrap" ref={sortRef}>
            <Button
              type="button"
              className={`model-sort-trigger${sortOpen ? " open" : ""}`}
              aria-haspopup="listbox"
              aria-expanded={sortOpen}
              aria-label={tr("Сортировка")}
              onClick={() => setSortOpen((open) => !open)}
            >
              <span>{tr(activeSortLabel)}</span>
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path d="M6 9l6 6 6-6" />
              </svg>
            </Button>
            {sortOpen && (
              <div
                className="model-sort-menu"
                role="listbox"
                aria-label={tr("Сортировка")}
              >
                {SORT_OPTIONS.map((opt) => {
                  const selected = sort === opt.value;
                  return (
                    <Button
                      key={opt.value}
                      type="button"
                      role="option"
                      aria-selected={selected}
                      className={`float-item model-sort-option${selected ? " selected" : ""}`}
                      onClick={() => {
                        setSort(opt.value);
                        setSortOpen(false);
                      }}
                    >
                      <span>{tr(opt.label)}</span>
                      {selected && (
                        <svg viewBox="0 0 24 24" aria-hidden="true">
                          <path d="M5 12.5l4.2 4.2L19 7" />
                        </svg>
                      )}
                    </Button>
                  );
                })}
              </div>
            )}
          </div>

          {hasUncensored && (
            <Button
              type="button"
              className={`model-chip model-uncensored-toggle${showUncensored ? " active" : ""}`}
              aria-pressed={showUncensored}
              onClick={toggleUncensored}
            >
              {tr("Без цензуры")}
            </Button>
          )}
        </div>

        <div
          className="model-filter-row"
          role="tablist"
          aria-label={tr("Категории моделей")}
        >
          <Button
            type="button"
            className={`model-chip${category === ALL_CATEGORY ? " active" : ""}`}
            onClick={() => setCategory(ALL_CATEGORY)}
          >
            {tr("Все")}
          </Button>
          <Button
            type="button"
            className={`model-chip${category === INSTALLED_CATEGORY ? " active" : ""}`}
            onClick={() => setCategory(INSTALLED_CATEGORY)}
          >
            {tr("Установленные")}
          </Button>
          {categories.map((cat) => (
            <Button
              key={cat}
              type="button"
              className={`model-chip${category === cat ? " active" : ""}${cat === UNCENSORED_CATEGORY ? " model-chip-uncensored" : ""}`}
              onClick={() => setCategory(cat)}
            >
              {tr(cat)}
            </Button>
          ))}
          {(hasVision || hasThinking) && (
            <span className="model-filter-sep" aria-hidden="true" />
          )}
          {hasVision && (
            <Button
              type="button"
              className={`model-chip model-chip-feature${onlyVision ? " active" : ""}`}
              aria-pressed={onlyVision}
              onClick={() => setOnlyVision((v) => !v)}
            >
              Vision
            </Button>
          )}
          {hasThinking && (
            <Button
              type="button"
              className={`model-chip model-chip-feature${onlyThinking ? " active" : ""}`}
              aria-pressed={onlyThinking}
              onClick={() => setOnlyThinking((v) => !v)}
            >
              Thinking
            </Button>
          )}
        </div>

        {showUncensored && hasUncensored && (
          <div className="model-uncensored-note" role="note">
            {tr(
              "Показаны модели с ослабленными ограничениями (uncensored / abliterated). Ответственность за их использование лежит на пользователе.",
            )}
          </div>
        )}
      </div>

      {filtered.length ? (
        filtered.map((m) => (
          <article key={m.id} className="model-card" data-model-id={m.id}>
            <h3>
              {m.name}{" "}
              <span className="model-tag">
                {m.categories
                  ?.filter((c) => c !== UNCENSORED_CATEGORY)
                  .join(" · ") ||
                  m.category ||
                  "Ollama"}
              </span>
              {m.uncensored && (
                <span className="model-tag model-tag-uncensored">
                  {tr("Без цензуры")}
                </span>
              )}
              {m.vision && (
                <span className="model-tag model-tag-feature">Vision</span>
              )}
              {m.thinking && (
                <span className="model-tag model-tag-feature">Thinking</span>
              )}
            </h3>
            <p>{m.description || tr("Локальная языковая модель.")}</p>
            <div className="model-meta">
              {m.size || "—"} · {m.memory || ""}
            </div>
            <div className="model-card-actions">
              <Button
                className={m.installed ? "secondary-button" : "primary-button"}
                disabled={pending === m.id || m.installed === null}
                data-action={m.installed ? "delete" : "pull"}
                onClick={() => action(m)}
              >
                {tr(m.installed ? "Удалить" : "Установить")}
              </Button>
              <Button
                className="model-cancel-button"
                data-action="cancel-pull"
                hidden={pending !== m.id}
                onClick={() => cancel(m.id)}
                data-tip={tr("Отменить загрузку")}
                data-tip-pos="top"
                data-tip-round=""
                aria-label={tr("Отменить загрузку")}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 6l12 12M18 6 6 18" />
                </svg>
              </Button>
            </div>
          </article>
        ))
      ) : (
        <div className="model-empty-filter">
          <div>{tr("По выбранным фильтрам модели не найдены.")}</div>
          <Button className="secondary-button" onClick={resetFilters}>
            {tr("Сбросить фильтры")}
          </Button>
        </div>
      )}
        </>
      )}
    </>
  );
}
