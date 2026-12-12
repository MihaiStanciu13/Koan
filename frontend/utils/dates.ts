export function firstReflectionDate(signupDate: Date): Date {
  const earliest = new Date(signupDate);
  earliest.setDate(earliest.getDate() + 7);
  // Find next Sunday on or after `earliest`. Sunday = 0 in JS.
  const daysToAdd = (7 - earliest.getDay()) % 7;
  const result = new Date(earliest);
  result.setDate(earliest.getDate() + daysToAdd);
  return result;
}

export function formatReflectionDate(d: Date): string {
  return d.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' });
  // e.g. "Sunday, May 10"
}

/**
 * Calendar date in the device's local time zone, as "YYYY-MM-DD".
 * Use this for every daily-signal key. `toISOString()` gives the UTC date,
 * which in Romania (UTC+2/+3) labelled yesterday's HealthKit data with the
 * day before yesterday.
 */
export function localDateString(d: Date = new Date()): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}
