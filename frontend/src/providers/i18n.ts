import type { I18nProvider } from "@refinedev/core";

// We don't actually localize anything — this exists solely so
// generateDefaultDocumentTitle's own i18n lookups ("documentTitle.default"/
// "documentTitle.suffix", see @refinedev/core) resolve to "Bhyad" instead
// of hardcoded "Refine"/" | Refine". Every other key just passes through
// exactly as it would with no i18nProvider configured at all.
export const i18nProvider: I18nProvider = {
  translate: (key, options, defaultMessage) => {
    if (key === "documentTitle.default") return "Bhyad";
    if (key === "documentTitle.suffix") return " | Bhyad";
    if (defaultMessage !== undefined) return defaultMessage;
    if (typeof options === "string") return options;
    return key;
  },
  changeLocale: async () => undefined,
  getLocale: () => "en",
};
