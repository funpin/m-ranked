"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Check, Loader2, RefreshCw, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { CatalogStatus } from "@/lib/catalog-api";
import { legacyDate } from "@/lib/format";
import { cn } from "@/lib/utils";

type StageId = "fetch" | "match" | "import" | "forecast" | "clean" | "own";
type StepState = "pending" | "running" | "done" | "error";

const STAGES: readonly { id: StageId; title: string; fallbackDesc: string }[] = [
  { id: "fetch", title: "Загрузка JSON", fallbackDesc: "Забираем config.js и файл m-rating.ru" },
  { id: "match", title: "Привязка вузов", fallbackDesc: "Сопоставляем названия с каталогом" },
  { id: "import", title: "Запись срезов", fallbackDesc: "Дописываем периоды и покрытие в БД" },
  { id: "forecast", title: "Прогноз М‑Рейтинга", fallbackDesc: "Пересчитываем текущие и итоговые месяцы" },
  { id: "clean", title: "Без накрутки v2", fallbackDesc: "Очищаем аномалии VK и MAX" },
  { id: "own", title: "Наш рейтинг v2", fallbackDesc: "Пересчитываем V₈₀%/√N и ERV" },
];

type Summary = {
  period?: string;
  importedPeriods?: number;
  linkedInstitutions?: number;
  addedLinks?: number;
  ratedInstitutions?: number;
  referenceInstitutions?: number;
};

type StreamEvent =
  | { type: "step"; stage: StageId; state: StepState; percent: number; detail: string }
  | { type: "done"; percent: number; location?: string; forecastWarning?: boolean; summary?: Summary }
  | { type: "error"; stage?: StageId; percent?: number; message: string };

type ProgressView = {
  phase: "idle" | "running" | "done" | "error";
  percent: number;
  activeStage: StageId;
  steps: Record<StageId, { state: StepState; detail: string }>;
  summary: Summary | null;
  forecastWarning: boolean;
  errorMessage: string | null;
};

function initialSteps(): Record<StageId, { state: StepState; detail: string }> {
  return Object.fromEntries(
    STAGES.map((stage) => [stage.id, { state: "pending" as StepState, detail: stage.fallbackDesc }]),
  ) as Record<StageId, { state: StepState; detail: string }>;
}

function idleView(): ProgressView {
  return {
    phase: "idle",
    percent: 0,
    activeStage: "fetch",
    steps: initialSteps(),
    summary: null,
    forecastWarning: false,
    errorMessage: null,
  };
}

function StageGlyph({ state }: { state: StepState }) {
  if (state === "running") return <Loader2 className="text-primary size-3.5 shrink-0 animate-spin" aria-hidden="true" />;
  if (state === "done") return <Check className="text-success size-3.5 shrink-0" aria-hidden="true" />;
  if (state === "error") return <XCircle className="text-destructive size-3.5 shrink-0" aria-hidden="true" />;
  return <span className="border-border inline-block size-3.5 shrink-0 rounded-full border" aria-hidden="true" />;
}

export function RatingRefreshCard({
  status, outcome, csrf, canEdit, initialCorrelation,
}: {
  status: CatalogStatus | null;
  outcome: string | undefined;
  csrf: string;
  canEdit: boolean;
  initialCorrelation: string;
}) {
  const router = useRouter();
  const [view, setView] = useState<ProgressView>(idleView);
  const [elapsedSec, setElapsedSec] = useState(0);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (view.phase !== "running") return;
    const started = Date.now();
    const timer = window.setInterval(() => {
      setElapsedSec((Date.now() - started) / 1000);
    }, 200);
    return () => window.clearInterval(timer);
  }, [view.phase]);

  useEffect(() => () => abortRef.current?.abort(), []);

  function applyEvent(event: StreamEvent) {
    if (event.type === "step") {
      setView((current) => {
        const nextSteps = { ...current.steps };
        if (event.stage in nextSteps) {
          nextSteps[event.stage] = { state: event.state, detail: event.detail };
        }
        return {
          ...current,
          phase: "running",
          percent: Math.max(current.percent, Math.min(100, event.percent)),
          activeStage: event.stage,
          steps: nextSteps,
        };
      });
      return;
    }
    if (event.type === "done") {
      setView((current) => {
        const nextSteps = { ...current.steps };
        for (const stage of STAGES) {
          if (nextSteps[stage.id].state === "running") {
            nextSteps[stage.id] = { ...nextSteps[stage.id], state: "done" };
          }
        }
        return {
          ...current,
          phase: "done",
          percent: 100,
          steps: nextSteps,
          summary: event.summary ?? null,
          forecastWarning: Boolean(event.forecastWarning),
          errorMessage: null,
        };
      });
      router.refresh();
      return;
    }
    if (event.type === "error") {
      setView((current) => {
        const stage = event.stage && event.stage in current.steps ? event.stage : current.activeStage;
        const nextSteps = { ...current.steps };
        nextSteps[stage] = { state: "error", detail: "Прервано с ошибкой" };
        return {
          ...current,
          phase: "error",
          percent: event.percent ?? Math.max(current.percent, 8),
          activeStage: stage,
          steps: nextSteps,
          errorMessage: event.message,
        };
      });
    }
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canEdit || view.phase === "running") return;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const steps = initialSteps();
    steps.fetch = { state: "running", detail: STAGES[0].fallbackDesc };
    setElapsedSec(0);
    setView({
      phase: "running",
      percent: 5,
      activeStage: "fetch",
      steps,
      summary: null,
      forecastWarning: false,
      errorMessage: null,
    });

    const correlationId = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : initialCorrelation;
    const body = new URLSearchParams({
      csrf_token: csrf,
      expected_row_version: "0",
      correlation_id: correlationId,
    });

    try {
      const response = await fetch("/manage/m-rating/update", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded",
          "X-Mranked-Response": "stream",
        },
        body: body.toString(),
        signal: controller.signal,
      });

      if (!response.ok || !response.body) {
        const message = response.status === 401
          ? "Не удалось обновить М‑Рейтинг: сессия истекла, войдите заново."
          : response.status === 403
            ? "Не удалось обновить М‑Рейтинг: недостаточно прав."
            : "Не удалось обновить М‑Рейтинг: сервис управления недоступен.";
        applyEvent({ type: "error", stage: "fetch", percent: 8, message });
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let newline = buffer.indexOf("\n");
        while (newline >= 0) {
          const line = buffer.slice(0, newline).trim();
          buffer = buffer.slice(newline + 1);
          if (line) {
            try {
              const parsed = JSON.parse(line) as StreamEvent;
              if (parsed.type === "done" || parsed.type === "error") finished = true;
              applyEvent(parsed);
            } catch { /* ignore malformed chunk */ }
          }
          newline = buffer.indexOf("\n");
        }
      }
      const trailing = buffer.trim();
      if (trailing) {
        try {
          const parsed = JSON.parse(trailing) as StreamEvent;
          if (parsed.type === "done" || parsed.type === "error") finished = true;
          applyEvent(parsed);
        } catch { /* ignore */ }
      }
      if (!finished) {
        applyEvent({
          type: "error",
          message: "Не удалось обновить М‑Рейтинг: соединение прервалось до завершения.",
        });
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      applyEvent({
        type: "error",
        message: "Не удалось обновить М‑Рейтинг: не удалось связаться с сервером.",
      });
    }
  }

  const period = status ? status.mRating.period || "ещё не загружен" : "статус не получен";
  const activeIndex = Math.max(0, STAGES.findIndex((stage) => stage.id === view.activeStage));
  const currentStage = STAGES[activeIndex] ?? STAGES[0];
  const running = view.phase === "running";

  return (
    <>
      {view.phase !== "idle" ? (
        <Card
          className="mb-5 block min-w-0 space-y-3 p-5 text-sm"
          role="status"
          aria-live="polite"
          data-testid="m-rating-progress"
        >
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <StageGlyph state={view.phase === "done" ? "done" : view.phase === "error" ? "error" : "running"} />
              <div className="min-w-0">
                <h2 className="font-heading text-sm font-semibold leading-tight">
                  {view.phase === "done"
                    ? "М‑Рейтинг и расчёты обновлены"
                    : view.phase === "error"
                      ? "Не удалось завершить обновление"
                      : "Обновляем официальный М‑Рейтинг"}
                </h2>
                <p className="text-muted-foreground mt-0.5 truncate text-xs">
                  {view.phase === "done"
                    ? "Официальные срезы загружены, прогноз и «Наш рейтинг» v2 пересчитаны"
                    : view.phase === "error"
                      ? `Сбой на шаге «${currentStage.title}»`
                      : `${currentStage.title}: ${view.steps[currentStage.id].detail}…`}
                </p>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-2 text-xs tabular-nums">
              <span className="text-muted-foreground font-mono">{elapsedSec.toFixed(1)} с</span>
              <span className="text-muted-foreground">
                {view.phase === "done" ? `${STAGES.length} из ${STAGES.length}` : `Шаг ${activeIndex + 1} из ${STAGES.length}`}
              </span>
              <span className="bg-muted text-foreground rounded-md px-2 py-0.5 font-mono font-semibold">
                {view.percent}%
              </span>
            </div>
          </div>

          <div
            className="bg-muted h-2 w-full overflow-hidden rounded-full"
            role="progressbar"
            aria-label="Прогресс обновления М‑Рейтинга"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={view.percent}
          >
            <div
              className={cn(
                "h-full rounded-full transition-[width] duration-300 ease-out",
                view.phase === "done" ? "bg-success" : view.phase === "error" ? "bg-destructive" : "bg-primary",
              )}
              style={{ width: `${view.percent}%` }}
            />
          </div>

          <ol className="grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {STAGES.map((stage) => {
              const info = view.steps[stage.id];
              return (
                <li
                  key={stage.id}
                  data-stage={stage.id}
                  data-state={info.state}
                  className={cn(
                    "min-w-0 rounded-lg border px-2.5 py-2 transition-colors",
                    info.state === "running" && "border-primary bg-primary/8",
                    info.state === "done" && "border-border bg-muted/40",
                    info.state === "error" && "border-destructive/50 bg-destructive/8",
                    info.state === "pending" && "border-border opacity-60",
                  )}
                >
                  <div className="flex min-w-0 items-center gap-1.5">
                    <StageGlyph state={info.state} />
                    <span className="truncate text-xs font-medium">{stage.title}</span>
                  </div>
                  <p className="text-muted-foreground mt-1 truncate pl-5 text-xs leading-snug" title={info.detail}>
                    {info.detail}
                  </p>
                </li>
              );
            })}
          </ol>

          {view.phase === "done" ? (
            <div className="border-success/30 bg-success/10 text-success rounded-lg border px-3 py-2 text-xs">
              <b>Готово:</b>{" "}
              {view.summary?.ratedInstitutions !== undefined && view.summary?.referenceInstitutions !== undefined
                ? `покрытие ${view.summary.ratedInstitutions} из ${view.summary.referenceInstitutions} вузов М‑Рейтинга`
                : "данные М‑Рейтинга обновлены"}
              {view.summary?.addedLinks ? ` (+${view.summary.addedLinks} новых привязок)` : ""}
              {view.summary?.period ? ` · период ${view.summary.period}` : ""}.
              {view.forecastWarning ? " Прогноз пересчитается в ночном задании." : ""}
            </div>
          ) : null}

          {view.phase === "error" && view.errorMessage ? (
            <div className="border-destructive/30 bg-destructive/10 text-destructive rounded-lg border px-3 py-2 text-xs" role="alert">
              {view.errorMessage}
            </div>
          ) : null}
        </Card>
      ) : null}

      <Card className="mb-5 block min-w-0 p-5 text-sm">
        <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <h2 className="font-heading text-lg font-semibold">Официальный М‑Рейтинг · соцсети</h2>
            <p className="text-muted-foreground mt-2 text-sm leading-relaxed">
              Для каждого вуза загружаются общий рейтинг соцсетей и отдельные места в Telegram, VK, MAX и Rutube.
              Последний период: <b>{period}</b>{status?.mRating.updatedAt ? ` · обновлено ${legacyDate(status.mRating.updatedAt, true)}` : ""}.
              Срезы загружаются этой кнопкой; покрытие на «Обзоре» обновляется сразу при добавлении и привязке вузов в каталоге.
            </p>
          </div>
          <form method="post" action="/manage/m-rating/update" onSubmit={handleSubmit}>
            <input type="hidden" name="csrf_token" value={csrf} />
            <input type="hidden" name="expected_row_version" value="0" />
            <input type="hidden" name="correlation_id" value={initialCorrelation} />
            <Button type="submit" variant="outline" disabled={!canEdit || running}>
              <RefreshCw data-icon="inline-start" className={cn(running && "animate-spin")} aria-hidden="true" />
              {running ? "Обновляется…" : view.phase === "error" ? "Повторить загрузку" : "Загрузить свежий М‑Рейтинг"}
            </Button>
          </form>
        </div>
        {view.phase === "idle" ? (
          outcome === "updated" ? <p className="text-success">Пять срезов М‑Рейтинга и покрытие вузов обновлены.</p>
            : outcome === "error" ? <p className="text-destructive">Не удалось обновить М‑Рейтинг: {status?.mRating.error || "неизвестная ошибка"}</p>
              : status?.mRating.error ? <p className="text-destructive">Последняя попытка: {status.mRating.error}</p> : null
        ) : null}
      </Card>
    </>
  );
}
