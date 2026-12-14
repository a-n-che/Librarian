const supportedLocales = ['ru', 'en']

export function enabledLocales(header) {
  const allowed = header?.split(',').map((value) => value.trim())
  const matches = supportedLocales.filter((locale) => allowed?.includes(locale))
  return matches.length ? matches : [...supportedLocales]
}

export function chooseLocale(allowed, preference, browserLanguages, fallback) {
  const candidates = [preference, ...browserLanguages, fallback]
  for (const candidate of candidates) {
    const language = candidate?.toLowerCase().split('-')[0]
    if (allowed.includes(language)) return language
  }
  return allowed[0]
}
