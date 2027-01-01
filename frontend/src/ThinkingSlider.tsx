import { useId, useRef } from "react";

export type ThinkingOption = { value: string; label: string };

/* Discrete slider for the thinking level: drag, click a stop, or use the
   arrow keys. The value stays one of the given options. */
export function ThinkingSlider({
  id,
  label,
  options,
  value,
  onChange,
  disabled = false,
}: {
  id?: string;
  label: string;
  options: ThinkingOption[];
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
}) {
  const trackRef = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const titleId = useId();
  const last = options.length - 1;
  const index = Math.max(
    0,
    options.findIndex((option) => option.value === value),
  );
  const pct = last > 0 ? (index / last) * 100 : 0;

  const choose = (next: number) => {
    const clamped = Math.min(last, Math.max(0, next));
    if (clamped !== index) onChange(options[clamped].value);
  };
  const fromClientX = (clientX: number) => {
    const rect = trackRef.current?.getBoundingClientRect();
    if (!rect?.width) return index;
    const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
    return Math.round(ratio * last);
  };

  return (
    <div className={"thinking-control" + (disabled ? " is-disabled" : "")}>
      <div className="thinking-head">
        <span className="thinking-title" id={titleId}>
          {label}
        </span>
        <span className="thinking-value">{options[index].label}</span>
      </div>
      <div
        ref={trackRef}
        id={id}
        className="thinking-track"
        role="slider"
        tabIndex={disabled ? -1 : 0}
        aria-labelledby={titleId}
        aria-valuemin={0}
        aria-valuemax={last}
        aria-valuenow={index}
        aria-valuetext={options[index].label}
        aria-disabled={disabled || undefined}
        onPointerDown={(event) => {
          if (disabled) return;
          event.preventDefault();
          event.currentTarget.focus({ preventScroll: true });
          event.currentTarget.setPointerCapture(event.pointerId);
          dragging.current = true;
          choose(fromClientX(event.clientX));
        }}
        onPointerMove={(event) => {
          if (disabled || !dragging.current) return;
          choose(fromClientX(event.clientX));
        }}
        onPointerUp={() => {
          dragging.current = false;
        }}
        onPointerCancel={() => {
          dragging.current = false;
        }}
        onKeyDown={(event) => {
          if (disabled) return;
          if (event.key === "ArrowRight" || event.key === "ArrowUp") {
            event.preventDefault();
            choose(index + 1);
          } else if (event.key === "ArrowLeft" || event.key === "ArrowDown") {
            event.preventDefault();
            choose(index - 1);
          } else if (event.key === "Home") {
            event.preventDefault();
            choose(0);
          } else if (event.key === "End") {
            event.preventDefault();
            choose(last);
          }
        }}
      >
        <div className="thinking-fill" style={{ width: `${pct}%` }} />
        {options.map((option, i) => (
          <span
            key={option.value}
            className={"thinking-stop" + (i <= index ? " is-passed" : "")}
            style={{ left: `${(i / last) * 100}%` }}
            aria-hidden="true"
          />
        ))}
        <span
          className="thinking-thumb"
          style={{ left: `${pct}%` }}
          aria-hidden="true"
        />
      </div>
      <div className="thinking-ends" aria-hidden="true">
        <span>{options[0].label}</span>
        <span>{options[last].label}</span>
      </div>
    </div>
  );
}
