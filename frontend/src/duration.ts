import { lang, tr } from "./i18n";

/* Shared human-readable duration, e.g. "1 мин 5 сек" or "5.3 сек". */
export function formatDuration(seconds: number) {
  if (seconds < 60) {
    return `${seconds.toFixed(1)} ${tr("сек")}`;
  }
  const total = Math.round(seconds);
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return secs > 0
    ? `${mins} ${tr("мин")} ${secs} ${tr("сек")}`
    : `${mins} ${tr("мин")}`;
}

/* Full-word duration, e.g. "3 минуты 37 секунд" / "3 minutes 37 seconds". */
export function formatDurationWords(seconds: number) {
  const total = Math.max(0, Math.round(seconds));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  if (lang === "en") {
    const parts: string[] = [];
    if (mins > 0) parts.push(`${mins} minute${mins === 1 ? "" : "s"}`);
    if (secs > 0 || mins === 0)
      parts.push(`${secs} second${secs === 1 ? "" : "s"}`);
    return parts.join(" ");
  }
  const plural = (n: number, forms: [string, string, string]) => {
    const lastTwo = n % 100;
    const last = n % 10;
    if (last === 1 && lastTwo !== 11) return forms[0];
    if (last >= 2 && last <= 4 && (lastTwo < 10 || lastTwo >= 20))
      return forms[1];
    return forms[2];
  };
  const parts: string[] = [];
  if (mins > 0)
    parts.push(`${mins} ${plural(mins, ["минута", "минуты", "минут"])}`);
  if (secs > 0 || mins === 0)
    parts.push(`${secs} ${plural(secs, ["секунда", "секунды", "секунд"])}`);
  return parts.join(" ");
}

/* Transfer speed in megabits per second, e.g. "12,4 Мбит/с". */
export function formatSpeed(bytesPerSecond: number) {
  const mbit = (bytesPerSecond * 8) / 1e6;
  const value = mbit.toLocaleString(lang === "en" ? "en-US" : "ru-RU", {
    maximumFractionDigits: mbit >= 100 ? 0 : 1,
  });
  return value + (lang === "en" ? " Mbps" : " Мбит/с");
}

/* Short remaining time, e.g. "~2 мин 10 сек". */
export function formatEta(seconds: number) {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return "~" + total + " " + tr("сек");
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return (
    "~" + mins + " " + tr("мин") + (secs ? " " + secs + " " + tr("сек") : "")
  );
}
