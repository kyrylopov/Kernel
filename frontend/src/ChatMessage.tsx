import { memo, useEffect, useId, useRef, useState } from "react";
import { Button } from "./Button";
import { markdown } from "./markdown";
import { tr } from "./i18n";
import { formatDuration } from "./duration";
import { formatThinkingDuration, splitThinkingContent } from "./thinking";
const MSG_ICONS = {
  copy: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/></svg>',
  speak:
    '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4V5Z"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>',
  stop: '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><rect width="12" height="12" x="6" y="6" rx="2" fill="currentColor" stroke="none"/></svg>',
  retry:
    '<svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>',
};
function imageMime(b64: string) {
  const h = String(b64).slice(0, 12);
  if (h.startsWith("/9j/")) return "image/jpeg";
  if (h.startsWith("iVBOR")) return "image/png";
  if (h.startsWith("R0lGOD")) return "image/gif";
  if (h.startsWith("UklGR")) return "image/webp";
  if (h.startsWith("Qk")) return "image/bmp";
  return "image/png";
}
export function imageSrc(b64: string) {
  return "data:" + imageMime(b64) + ";base64," + b64;
}

export type Message = {
  role: "user" | "assistant";
  content: string;
  thinking?: string;
  thinking_elapsed?: number | null;
  elapsed?: number;
  context_tokens?: number | null;
  context_exact?: boolean;
  context_limit?: number;
  history_trimmed?: boolean;
  truncated?: boolean;
  truncation_reason?: string | null;
  files?: { name: string; content?: string }[];
  images?: string[];
  image_names?: string[];
};
export type MessageActions = {
  copy: (s: string) => void;
  speak: (s: string, source?: string) => void;
  retry?: (i: number, anchor: HTMLButtonElement) => void;
  menu?: (b: HTMLButtonElement, i: number) => void;
  view: (src: string, name: string) => void;
};
type Props = {
  message: Message;
  index: number;
  language: string;
  actions?: MessageActions;
  className?: string;
  stage?: string;
  error?: string;
  animate?: boolean;
  streaming?: boolean;
  showThinking?: boolean;
};
function Icon({
  icon,
  label,
  click,
  className,
}: {
  icon: keyof typeof MSG_ICONS;
  label: string;
  click: (button: HTMLButtonElement) => void;
  className?: string;
}) {
  return (
    <Button
      className={className ? "msg-icon " + className : "msg-icon"}
      aria-label={label}
      data-tip={label}
      data-tip-always=""
      data-tip-pos="top"
      onClick={(event) => click(event.currentTarget)}
      dangerouslySetInnerHTML={{ __html: MSG_ICONS[icon] }}
    />
  );
}
function SpeakButton({
  text,
  speak,
}: {
  text: string;
  speak?: (s: string, source?: string) => void;
}) {
  const id = useId();
  const [active, setActive] = useState(false);
  useEffect(() => {
    const onState = (e: Event) => {
      const detail = (e as CustomEvent<{ source?: string | null }>).detail;
      setActive(detail?.source === id);
    };
    window.addEventListener("tts-state", onState);
    return () => window.removeEventListener("tts-state", onState);
  }, [id]);
  return (
    <Icon
      icon={active ? "stop" : "speak"}
      label={active ? tr("Остановить") : tr("Озвучить")}
      className={active ? "speaking" : undefined}
      click={() => speak?.(text, id)}
    />
  );
}
function Answer({
  text,
  copy,
}: {
  text: string;
  copy?: (text: string) => void;
}) {
  const parts = text.split(
    /^```([\w+.#-]*)[ \t]*\r?\n([\s\S]*?)(?:^```[ \t]*\r?$|(?![\s\S]))/gm,
  );
  return (
    <div className="message-content">
      {parts.map((part, i) => {
        if (i % 3 === 1) return null;
        if (i % 3 === 2)
          return (
            <div key={i} className="answer-code">
              <div>
                <span>{parts[i - 1] || tr("Код")}</span>
                <Button type="button" onClick={() => copy?.(part)}>
                  {tr("Копировать код")}
                </Button>
              </div>
              <pre>
                <code>{part}</code>
              </pre>
            </div>
          );
        return part ? (
          <div key={i} dangerouslySetInnerHTML={{ __html: markdown(part) }} />
        ) : null;
      })}
    </div>
  );
}

function ReasoningBlock({
  text,
  elapsed,
  active,
  hasAnswer,
}: {
  text: string;
  elapsed?: number | null;
  active: boolean;
  hasAnswer: boolean;
}) {
  const userToggled = useRef(false);
  const [open, setOpen] = useState(active && !hasAnswer);
  const bodyId = useId();

  useEffect(() => {
    if (userToggled.current) return;
    setOpen(active && !hasAnswer);
  }, [active, hasAnswer]);

  const title =
    active && !hasAnswer
      ? tr("Думаю…")
      : formatThinkingDuration(elapsed);

  return (
    <div className={"reasoning-block" + (open ? " is-open" : "")}>
      <Button
        type="button"
        className="reasoning-toggle"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => {
          userToggled.current = true;
          setOpen((prev) => !prev);
        }}
      >
        <svg
          className="reasoning-chevron"
          viewBox="0 0 16 16"
          aria-hidden="true"
        >
          <path
            d="M6 3.5 10.5 8 6 12.5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
        <span className={active && !hasAnswer ? "reasoning-label is-live" : "reasoning-label"}>
          {title}
        </span>
      </Button>
      {open && (
        <div className="reasoning-body" id={bodyId}>
          <div dangerouslySetInnerHTML={{ __html: markdown(text) }} />
        </div>
      )}
    </div>
  );
}

export const ChatMessage = memo(function ChatMessage({
  message: m,
  index,
  actions,
  className,
  stage,
  error,
  animate,
  streaming = false,
  showThinking = false,
}: Props) {
  const user = m.role === "user";
  const rawText = m.content || "";
  const split = user
    ? { thinking: "", answer: rawText }
    : splitThinkingContent(rawText, m.thinking || "");
  const answerText = split.answer;
  const thinkingText = split.thinking;
  const showReasoningBlock = !user && showThinking && thinkingText.length > 0;
  const copyValue = user ? rawText : answerText;
  const isThinkingPhase = streaming && !answerText.trim() && thinkingText.length > 0;
  return (
    <div
      className={"message " + m.role + (className ? " " + className : "")}
      style={animate ? undefined : { animation: "none" }}
    >
      <div className="message-avatar">{user ? tr("Я") : "K"}</div>
      <div className="message-main">
        {user ? (
          <div className="message-content">
            {m.images?.length ? (
              <div className="message-images">
                {m.images.map((b, i) => {
                  const name = m.image_names?.[i] || tr("Изображение"),
                    src = imageSrc(b);
                  return (
                    <Button
                      key={i}
                      className="msg-thumb"
                      aria-label={tr("Открыть изображение") + ": " + name}
                      onClick={() => actions?.view(src, name)}
                    >
                      <img src={src} alt={name} draggable={false} />
                    </Button>
                  );
                })}
              </div>
            ) : null}
            {rawText.split("\n").map((line, i) => (
              <span key={i}>
                {i > 0 && <br />}
                {line}
              </span>
            ))}
            {!m.images?.length &&
              m.image_names?.map((name, i) => (
                <span className="message-file" key={i}>
                  ▧ {name}
                </span>
              ))}
            {m.files?.map((file, i) => (
              <span className="message-file" key={i}>
                ▤ {file.name}
              </span>
            ))}
          </div>
        ) : stage || error ? (
          <div className="message-content">
            {error ? (
              <p className="error-text">{error}</p>
            ) : (
              <span className="typing">{stage}</span>
            )}
          </div>
        ) : (
          <>
            {showReasoningBlock && (
              <ReasoningBlock
                text={thinkingText}
                elapsed={m.thinking_elapsed}
                active={isThinkingPhase}
                hasAnswer={answerText.trim().length > 0}
              />
            )}
            {answerText.trim().length > 0 && (
              <Answer text={answerText} copy={actions?.copy} />
            )}
          </>
        )}
        {!user &&
          !stage &&
          !error &&
          (m.elapsed != null || m.history_trimmed || m.truncated) && (
            <div className="answer-info">
              {m.elapsed != null && (
                <span>{formatDuration(m.elapsed)}</span>
              )}
              {m.history_trimmed && (
                <span>{tr("Ранние сообщения не вошли в контекст")}</span>
              )}
              {m.truncated && (
                <strong>
                  {tr(
                    m.truncation_reason === "interrupted"
                      ? "Ответ неполный: связь с Ollama прервалась"
                      : "Достигнут лимит ответа",
                  )}
                </strong>
              )}
            </div>
          )}
        {!error && (!stage || actions) && (
          <div className="message-actions">
            <Icon
              icon="copy"
              label={tr("Копировать")}
              click={() => actions?.copy(copyValue)}
            />
            {user && (!actions || actions.menu) && (
              <Button
                className="msg-dots"
                aria-label={tr("Действия")}
                aria-haspopup="menu"
                data-tip={tr("Действия")}
                data-tip-always=""
                data-tip-pos="top"
                onClick={(e) => {
                  e.stopPropagation();
                  actions?.menu?.(e.currentTarget, index);
                }}
              >
                <svg className="ico dots-ico" viewBox="0 0 24 24" aria-hidden="true">
                  <circle cx="5" cy="12" r="1.7" fill="currentColor" stroke="none" />
                  <circle cx="12" cy="12" r="1.7" fill="currentColor" stroke="none" />
                  <circle cx="19" cy="12" r="1.7" fill="currentColor" stroke="none" />
                </svg>
              </Button>
            )}
            {!user && <SpeakButton text={answerText} speak={actions?.speak} />}
            {!user && (!actions || actions.retry) && (
              <Icon
                icon="retry"
                label={tr("Повторить")}
                click={(button) => actions?.retry?.(index, button)}
              />
            )}
          </div>
        )}
      </div>
    </div>
  );
});
