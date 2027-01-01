import { useEffect, useState } from "react";
import { Button } from "./Button";
import { ThinkingSlider } from "./ThinkingSlider";
import { tr } from "./i18n";

/* Same thinking levels as the Kernel Code composer popover. */
const LEVEL_LABELS: Record<string, string> = {
  low: tr("Низкий"),
  medium: tr("Средний"),
  high: tr("Высокий"),
  max: tr("Максимальный"),
};

function toCodeLevel(key: string): string {
  switch (key) {
    case "low":
    case "minimal":
    case "off":
    case "none":
    case "false":
    case "__bool__:false":
      return "low";
    case "high":
      return "high";
    case "xhigh":
    case "max":
    case "on":
    case "true":
    case "__bool__:true":
      return "max";
    default:
      return "medium";
  }
}

/* The hidden native select stays the source of truth for the controller;
   the slider only moves it and fires the same change event. */
function ChatThinkingControl() {
  const [value, setValue] = useState("medium");

  useEffect(() => {
    const sel = document.getElementById(
      "settingThinking",
    ) as HTMLSelectElement | null;
    if (!sel) return;
    const sync = () => setValue(toCodeLevel(sel.value));
    const onOptions = (event: Event) => {
      const detail = (
        event as CustomEvent<{ valueKey?: string }>
      ).detail;
      setValue(toCodeLevel(detail?.valueKey ?? sel.value));
    };
    sync();
    sel.addEventListener("change", sync);
    sel.addEventListener("sync-selection", sync);
    sel.addEventListener("thinking-options", onOptions);
    return () => {
      sel.removeEventListener("change", sync);
      sel.removeEventListener("sync-selection", sync);
      sel.removeEventListener("thinking-options", onOptions);
    };
  }, []);

  const commit = (next: string) => {
    const sel = document.getElementById(
      "settingThinking",
    ) as HTMLSelectElement | null;
    if (!sel || sel.value === next) return;
    sel.value = next;
    sel.dispatchEvent(new Event("change"));
  };

  return (
    <ThinkingSlider
      id="chatThinking"
      label={tr("Уровень мышления")}
      options={Object.entries(LEVEL_LABELS).map(([level, label]) => ({
        value: level,
        label,
      }))}
      value={value}
      onChange={commit}
    />
  );
}

export function ChatOptions() {
  return (
    <>
      <div className="float-menu chat-options" id="chatOptions" hidden>
        <label htmlFor="modelSelect">{tr("Модель")}</label>
        <select id="modelSelect" aria-label={tr("Выбрать модель")}>
          <option>{tr("Загрузка моделей…")}</option>
        </select>
        <Button className="float-item" id="addChatModel">
          {tr("＋ Добавить модель")}
        </Button>
        <Button className="float-item" id="chatModelRefresh">
          <svg
            className="kc-icon"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.75"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M20 5v5h-5m5 0a8 8 0 1 0-1.6 7" />
          </svg>
          {tr("Обновить список моделей")}
        </Button>
        <select
          className="cs-native"
          id="settingThinking"
          aria-hidden="true"
          tabIndex={-1}
        >
          <option value="low">Низкий</option>
          <option value="medium">Средний</option>
          <option value="high">Высокий</option>
          <option value="max">Максимальный</option>
        </select>
        <ChatThinkingControl />
      </div>
    </>
  );
}
