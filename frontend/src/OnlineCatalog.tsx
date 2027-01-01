import { useCallback, useEffect, useState } from "react";
import { Button } from "./Button";

export type OnlineQuant = {
  quant: string;
  pull_id: string;
  size_bytes: number;
  size: string;
  memory: string;
  description: string;
  recommended: boolean;
  tier?: "compact" | "recommended" | "quality" | null;
};

export type OnlineModel = {
  repo_id: string;
  name: string;
  author: string;
  downloads: number;
  likes: number;
  last_modified: string;
  uncensored: boolean;
  code: boolean;
  vision: boolean;
  thinking: boolean;
  quants: OnlineQuant[];
};

export type OnlineSearchResult = {
  ok: boolean;
  error?: string;
  models: OnlineModel[];
};

export type OnlineQuantsResult = {
  ok: boolean;
  error?: string;
  repo_id?: string;
  name?: string;
  quants: OnlineQuant[];
};

const ONLINE_CATEGORIES = [
  { id: "popular", label: "Популярные" },
  { id: "uncensored", label: "Без цензуры" },
  { id: "code", label: "Для кода" },
  { id: "vision", label: "Vision" },
  { id: "thinking", label: "Thinking" },
  { id: "newest", label: "Новинки" },
] as const;

function formatCount(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return "0";
  if (value >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `${(value / 1_000).toFixed(1)}K`;
  return String(value);
}

type Props = {
  pending: string | null;
  tr: (text: string, vars?: Record<string, string>) => string;
  searchOnline: (
    query: string,
    category: string,
    includeUncensored: boolean,
  ) => Promise<OnlineSearchResult>;
  loadQuants: (repoId: string) => Promise<OnlineQuantsResult>;
  onInstall: (pullId: string) => void;
};

export function OnlineCatalog({
  pending,
  tr,
  searchOnline,
  loadQuants,
  onInstall,
}: Props) {
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState<string>("popular");
  const [models, setModels] = useState<OnlineModel[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [pickerModel, setPickerModel] = useState<OnlineModel | null>(null);
  const [quants, setQuants] = useState<OnlineQuant[]>([]);
  const [quantsLoading, setQuantsLoading] = useState(false);
  const [quantsError, setQuantsError] = useState<string | null>(null);
  const [selectedQuant, setSelectedQuant] = useState<string>("");

  const runSearch = useCallback(
    async (q: string, cat: string) => {
      setLoading(true);
      setError(null);
      try {
        const res = await searchOnline(q, cat, true);
        if (!res || !res.ok) {
          setError(
            res?.error || tr("Не удалось загрузить каталог Hugging Face."),
          );
          setModels([]);
        } else {
          setModels(res.models || []);
        }
      } catch (err) {
        setError(String(err));
        setModels([]);
      } finally {
        setLoading(false);
      }
    },
    [searchOnline, tr],
  );

  useEffect(() => {
    void runSearch(query, category);
  }, [category]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!pickerModel) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPickerModel(null);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [pickerModel]);

  const openQuantPicker = async (model: OnlineModel) => {
    setPickerModel(model);
    setQuants([]);
    setSelectedQuant("");
    setQuantsError(null);
    setQuantsLoading(true);
    try {
      const res = await loadQuants(model.repo_id);
      if (!res || !res.ok) {
        setQuantsError(
          res?.error || tr("Не удалось получить список квантизаций."),
        );
      } else {
        const list = res.quants || [];
        setQuants(list);
        const rec =
          list.find((q) => q.tier === "recommended" || q.recommended) ||
          list[0];
        if (rec) setSelectedQuant(rec.pull_id);
      }
    } catch (err) {
      setQuantsError(String(err));
    } finally {
      setQuantsLoading(false);
    }
  };

  const activeQuant = quants.find((q) => q.pull_id === selectedQuant) || null;

  const confirmInstall = () => {
    if (!activeQuant) return;
    const pullId = activeQuant.pull_id;
    setPickerModel(null);
    onInstall(pullId);
  };

  return (
    <>
      <div className="model-catalog-controls">
        <form
          className="model-search-row"
          onSubmit={(e) => {
            e.preventDefault();
            void runSearch(query, category);
          }}
        >
          <input
            type="search"
            className="model-search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={tr("Например: qwen, llama, gemma, abliterated, coder...")}
            aria-label={tr("Поиск моделей на Hugging Face")}
          />
          <Button
            type="submit"
            className="primary-button model-search-submit"
            disabled={loading}
          >
            {tr(loading ? "Поиск..." : "Найти")}
          </Button>
        </form>

        <div
          className="model-filter-row"
          role="tablist"
          aria-label={tr("Категории онлайн-поиска")}
        >
          {ONLINE_CATEGORIES.map((cat) => (
            <Button
              key={cat.id}
              type="button"
              className={`model-chip${category === cat.id ? " active" : ""}${cat.id === "uncensored" ? " model-chip-uncensored" : ""}`}
              onClick={() => setCategory(cat.id)}
            >
              {tr(cat.label)}
            </Button>
          ))}
        </div>

        <div className="model-online-hint" role="note">
          {tr(
            "Живой поиск GGUF-моделей напрямую из Hugging Face. Нажмите «Выбрать квантизацию», чтобы подобрать размер под ваш компьютер.",
          )}
        </div>
      </div>

      {loading && (
        <div className="model-empty-filter">
          <div>{tr("Загружаем модели из Hugging Face...")}</div>
        </div>
      )}

      {!loading && error && (
        <div className="model-empty-filter">
          <div>{error}</div>
          <Button
            type="button"
            className="secondary-button"
            onClick={() => void runSearch(query, category)}
          >
            {tr("Повторить")}
          </Button>
        </div>
      )}

      {!loading && !error && models.length === 0 && (
        <div className="model-empty-filter">
          <div>{tr("По этому запросу GGUF-модели не найдены.")}</div>
        </div>
      )}

      {!loading &&
        !error &&
        models.map((m) => (
          <article
            key={m.repo_id}
            className="model-card model-card-online"
            data-repo-id={m.repo_id}
          >
            <h3>
              {m.name}{" "}
              {m.uncensored && (
                <span className="model-tag model-tag-uncensored">
                  {tr("Без цензуры")}
                </span>
              )}
              {m.code && <span className="model-tag">{tr("Для кода")}</span>}
              {m.vision && (
                <span className="model-tag model-tag-feature">Vision</span>
              )}
              {m.thinking && (
                <span className="model-tag model-tag-feature">Thinking</span>
              )}
            </h3>
            <p className="model-online-repo">{m.repo_id}</p>
            <div className="model-meta">
              {tr("Автор")}: {m.author} · {tr("Скачиваний")}:{" "}
              {formatCount(m.downloads)} · ♥ {formatCount(m.likes)}
            </div>
            <div className="model-card-actions">
              <Button
                type="button"
                className="primary-button"
                disabled={pending !== null}
                onClick={() => void openQuantPicker(m)}
              >
                {tr("Выбрать квантизацию")}
              </Button>
            </div>
          </article>
        ))}

      {pickerModel && (
        <div
          className="model-quant-backdrop"
          role="presentation"
          onClick={(e) => {
            if (e.target === e.currentTarget) setPickerModel(null);
          }}
        >
          <div
            className="model-quant-modal"
            role="dialog"
            aria-modal="true"
            aria-label={tr("Выбор квантизации")}
          >
            <div className="model-quant-header">
              <div>
                <h3>{pickerModel.name}</h3>
                <div className="model-quant-sub">{pickerModel.repo_id}</div>
              </div>
              <Button
                type="button"
                className="model-cancel-button"
                aria-label={tr("Закрыть")}
                onClick={() => setPickerModel(null)}
              >
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path d="M6 6l12 12M18 6 6 18" />
                </svg>
              </Button>
            </div>

            <div className="model-quant-tip">
              {tr(
                "Не знаете, что выбрать? Берите вариант «Рекомендуется» (обычно Q4_K_M). «Компактная» проще по уму, но легче поместится на слабом ПК. «Макс. качество» умнее, но требует много памяти.",
              )}
            </div>

            <div className="model-quant-list">
              {quantsLoading && (
                <div className="model-quant-status">
                  {tr("Загружаем доступные размеры и квантизации...")}
                </div>
              )}
              {!quantsLoading && quantsError && (
                <div className="model-quant-status">{quantsError}</div>
              )}
              {!quantsLoading && !quantsError && quants.length === 0 && (
                <div className="model-quant-status">
                  {tr(
                    "В этом репозитории не найдены отдельные файлы квантизации GGUF.",
                  )}
                </div>
              )}
              {!quantsLoading &&
                !quantsError &&
                quants.map((q) => {
                  const active = selectedQuant === q.pull_id;
                  const tier =
                    q.tier ?? (q.recommended ? "recommended" : null);
                  return (
                    <Button
                      key={q.pull_id}
                      type="button"
                      className={`model-quant-item${tier ? ` tier-${tier}` : ""}${active ? " selected" : ""}`}
                      aria-pressed={active}
                      onClick={() => setSelectedQuant(q.pull_id)}
                    >
                      <div className="model-quant-item-top">
                        <span className="model-quant-code">{q.quant}</span>
                        {tier === "compact" && (
                          <span className="model-tag model-tag-compact">
                            {tr("Компактная · слабее")}
                          </span>
                        )}
                        {tier === "recommended" && (
                          <span className="model-tag model-tag-recommended">
                            {tr("Рекомендуется")}
                          </span>
                        )}
                        {tier === "quality" && (
                          <span className="model-tag model-tag-quality">
                            {tr("Макс. качество")}
                          </span>
                        )}
                        <span className="model-quant-size">{q.size}</span>
                      </div>
                      <div className="model-quant-desc">
                        {tr(q.description)}
                        {q.memory ? ` · ${tr(q.memory)}` : ""}
                      </div>
                    </Button>
                  );
                })}
            </div>

            <div className="model-quant-actions">
              <Button
                type="button"
                className="secondary-button"
                onClick={() => setPickerModel(null)}
              >
                {tr("Отмена")}
              </Button>
              <Button
                type="button"
                className="primary-button"
                disabled={!activeQuant || pending !== null}
                onClick={confirmInstall}
              >
                {activeQuant
                  ? `${tr("Установить")} ${activeQuant.quant} (${activeQuant.size})`
                  : tr("Установить")}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
