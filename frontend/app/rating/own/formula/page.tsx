import { permanentRedirect } from "next/navigation";
import { queryHref, type SearchParams } from "@/lib/params";
import { normalizeMonth } from "@/lib/rating";

export const dynamic = "force-dynamic";

/** Прежний подраздел «Наша формула» теперь является единственной страницей «Нашего рейтинга». */
export default async function OwnFormulaRedirectPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const month = normalizeMonth((await searchParams).month);
  permanentRedirect(queryHref("/rating/own", { month: month ?? undefined }));
}
