export function externalUrl(value: unknown): string | undefined {
  if (typeof value !== "string" || !/^https?:\/\//i.test(value) || /[\x00-\x1f\x7f]/.test(value)) return;
  try {
    return new URL(value).href;
  } catch {
    return undefined;
  }
}
