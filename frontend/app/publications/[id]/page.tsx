import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PublicationDetail } from "@/components/publication-detail";
import { ApiFailureState } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { getCachedPublication } from "@/lib/request-cache";
import type { AnalysisLoad } from "@/lib/anomaly";
import { loadPublicationHistory, reportDetailFailure } from "@/lib/detail-data";
import { publicationHref, UUID_PATTERN } from "@/lib/entity-routes";
import { PLATFORM_LONG_LABELS } from "@/lib/format";
import { normalizeHistoryLimit, queryHref, type SearchParams } from "@/lib/params";
import { FULL_PUBLICATION_HISTORY_LIMIT } from "@/lib/types";
import { anomalyReportVisible } from "@/lib/anomaly-visibility";
import { loadNeighborContext } from "@/lib/neighbor-context-loader";
import { previewHistory } from "@/lib/history-data";

export const dynamic = "force-dynamic";

type Props = { params: Promise<{ id: string }>; searchParams: Promise<SearchParams> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const { id } = await params;
  if (!UUID_PATTERN.test(id)) notFound();
  try {
    const publication = await getCachedPublication(id);
    return { title: `Публикация ${PLATFORM_LONG_LABELS[publication.platform]} №${publication.displayExternalId ?? publication.externalId ?? publication.legacyId}`,
      description: "История просмотров, реакций и других показателей публикации.",
      alternates: { canonical: publicationHref(publication.publicationId) } };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) notFound();
    return { title: "Публикация", alternates: { canonical: publicationHref(id) } };
  }
}

export default async function PublicationPage({ params, searchParams }: Props) {
  const [{ id }, query] = await Promise.all([params, searchParams]);
  if (!UUID_PATTERN.test(id)) notFound();
  const historyLimit = normalizeHistoryLimit(query.history_limit);
  // Анализ запускается сразу, но страница его не ждёт: история и графики
  // уходят клиенту первыми, а карточка анализа догружается следом под
  // скелетоном. Сбой анализа не роняет страницу — карточка скажет, что
  // результата нет.
  const analysis: Promise<AnalysisLoad> | null = anomalyReportVisible()
    ? api.publicationAnomalyAnalysis(id).then((value) => ({ value, failed: false }), () => ({ value: null, failed: true }))
    : null;
  let history;
  try {
    history = await loadPublicationHistory(id, undefined, FULL_PUBLICATION_HISTORY_LIMIT);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) notFound();
    reportDetailFailure(`publication:${id}`, error);
    return <ApiFailureState retryHref={queryHref(publicationHref(id), { history_limit: historyLimit })} />;
  }
  const localContextEnabled = process.env.MRANKED_RESEARCH_PREVIEW === "enabled";
  const contextualAnalysis = analysis && localContextEnabled
    ? analysis.then(async (load): Promise<AnalysisLoad> => {
      if (load.failed || !load.value) return load;
      try {
        return { ...load, neighborContext: await loadNeighborContext(history, load.value) };
      } catch {
        return { ...load, neighborContextFailed: true };
      }
    }) : analysis;
  // В первый ответ — только то, что видно сразу; остальное браузер догрузит.
  const preview = previewHistory(history.items, historyLimit);
  return <PublicationDetail history={{ ...history, items: preview.rows }} historyLimit={historyLimit} analysis={contextualAnalysis}
    sampledIds={preview.sampledIds} totalPoints={preview.totalPoints} />;
}
