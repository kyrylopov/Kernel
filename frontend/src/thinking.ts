import { tr } from "./i18n";

export type ThinkingValue = string | boolean;

export type ModelThinkingInfo = {
  mode: "levels" | "toggle" | "none";
  values: ThinkingValue[];
  default: ThinkingValue | null;
  source: "declared" | "fallback" | "unsupported";
};

export const FALLBACK_THINKING_INFO: ModelThinkingInfo = {
  mode: "levels",
  values: ["low", "medium", "high"],
  default: "medium",
  source: "fallback",
};

const VALUE_ORDER = [
  "off",
  "none",
  "minimal",
  "low",
  "medium",
  "high",
  "xhigh",
  "max",
  "on",
];

function rank(v: ThinkingValue): number {
  if (v === false) return -1;
  if (v === true) return VALUE_ORDER.length + 1;
  const idx = VALUE_ORDER.indexOf(String(v).trim().toLowerCase());
  return idx === -1 ? VALUE_ORDER.length : idx;
}

export function thinkingValueKey(value: ThinkingValue): string {
  if (typeof value === "boolean") return value ? "__bool__:true" : "__bool__:false";
  return String(value).trim().toLowerCase();
}

export function parseThinkingValueKey(key: string): ThinkingValue {
  if (key === "__bool__:true") return true;
  if (key === "__bool__:false") return false;
  return String(key).trim().toLowerCase();
}

export function sameThinkingValue(a: ThinkingValue | null | undefined, b: ThinkingValue | null | undefined): boolean {
  if (a == null || b == null) return false;
  if (typeof a === "boolean" || typeof b === "boolean") {
    return typeof a === "boolean" && typeof b === "boolean" && a === b;
  }
  return String(a).trim().toLowerCase() === String(b).trim().toLowerCase();
}

export function thinkingLabel(value: ThinkingValue): string {
  if (value === false) return tr("Выкл");
  if (value === true) return tr("Вкл");
  switch (String(value).trim().toLowerCase()) {
    case "off":
    case "none":
      return tr("Выкл");
    case "on":
      return tr("Вкл");
    case "minimal":
      return tr("Минимальный");
    case "low":
      return tr("Низкий");
    case "medium":
      return tr("Средний");
    case "high":
      return tr("Высокий");
    case "xhigh":
      return tr("Очень высокий");
    case "max":
      return tr("Максимальный");
    default: {
      const text = String(value).trim();
      return text ? text[0].toUpperCase() + text.slice(1) : "";
    }
  }
}

export function highestThinkingValue(values: ThinkingValue[]): ThinkingValue | null {
  if (!values.length) return null;
  const strings = values.filter((v): v is string => typeof v === "string");
  if (strings.length) {
    return strings.reduce((best, cur) => (rank(cur) > rank(best) ? cur : best));
  }
  if (values.includes(true)) return true;
  return values[values.length - 1];
}

export function resolveSelectedThinkingValue(
  info: ModelThinkingInfo,
  savedForModel: ThinkingValue | undefined,
  legacyLevel?: string,
): ThinkingValue | null {
  if (info.mode === "none" || !info.values.length) return null;

  const pick = (candidate: ThinkingValue | null | undefined): ThinkingValue | null => {
    if (candidate == null) return null;
    const exact = info.values.find((v) => sameThinkingValue(v, candidate));
    if (exact !== undefined) return exact;
    if (typeof candidate === "string") {
      const low = candidate.trim().toLowerCase();
      if (low === "max") return highestThinkingValue(info.values);
      if (low === "off" || low === "none" || low === "false") {
        if (info.values.includes(false)) return false;
        return info.values[0];
      }
      if (low === "on" || low === "true") {
        if (info.values.includes(true)) return true;
        return highestThinkingValue(info.values);
      }
    }
    return null;
  };

  if (savedForModel !== undefined) {
    const match = pick(savedForModel);
    if (match !== null) return match;
  }
  if (info.default !== null) {
    const match = pick(info.default);
    if (match !== null) return match;
  }
  if (legacyLevel) {
    const match = pick(legacyLevel);
    if (match !== null) return match;
  }
  return info.values[0];
}

export type SplitThinkingResult = {
  thinking: string;
  answer: string;
};

/**
 * Separate reasoning from the visible answer.
 * Supports explicit `message.thinking` and inline `<think>` / `<thinking>` tags
 * while leaving fenced and inline code blocks untouched.
 * A tag that is only mentioned in the answer stays plain text by the rules of
 * ThinkFilter in backend/services/chat_stream.py; tests/think_cases.json checks both.
 */
export function splitThinkingContent(
  rawContent: string,
  explicitThinking = "",
): SplitThinkingResult {
  const source = String(rawContent ?? "");
  const thinkingParts: string[] = [];
  if (explicitThinking) thinkingParts.push(explicitThinking);

  const openTag = /<think(?:ing)?>/iy;
  const blockText = /[\p{L}\p{N}\r\n]/uy;
  const closeTags = [...source.matchAll(/<\/think(?:ing)?>/gi)];

  let answer = "";
  let i = 0;
  let started = false;
  let inFence = false;
  let inInline = false;

  while (i < source.length) {
    const ch = source[i];
    if (ch === "`") {
      let run = 0;
      while (i + run < source.length && source[i + run] === "`") run += 1;
      if (run >= 3) {
        inFence = !inFence;
        answer += source.slice(i, i + 3);
        i += 3;
        continue;
      }
      if (!inFence) inInline = !inInline;
      answer += source.slice(i, i + run);
      i += run;
      continue;
    }

    openTag.lastIndex = i;
    if (ch === "<" && !inFence && !inInline && openTag.test(source)) {
      const start = openTag.lastIndex;
      blockText.lastIndex = start;
      while (closeTags.length && closeTags[0].index < start) closeTags.shift();
      if (closeTags.length && (!started || blockText.test(source))) {
        const [close] = closeTags;
        thinkingParts.push(source.slice(start, close.index));
        i = close.index + close[0].length;
        continue;
      }
    }

    answer += ch;
    started ||= ch.trim() !== "";
    i += 1;
  }

  const thinking = thinkingParts.join("");
  const cleanAnswer = thinking ? answer.replace(/^\s+/, "") : answer;
  return {
    thinking,
    answer: cleanAnswer,
  };
}

export function formatThinkingDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return tr("Рассуждения");
  const rounded = Math.max(1, Math.round(seconds));
  return tr("Рассуждал {n} с", { n: rounded });
}
