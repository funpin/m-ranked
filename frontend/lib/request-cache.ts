import { cache } from "react";
import { api } from "./api";

/** Per-request deduplication for Server Components (`RootLayout`,
 *  `generateMetadata`, and detail pages) so canonical entity metadata is
 *  fetched once per SSR render instead of once per caller. */
export const getCachedAccount = cache((id: string) => api.account(id));
export const getCachedPublication = cache((id: string) => api.publication(id));
