"use client";

import { MethodNote } from "@/components/method-note";
import { FINDINGS_SOURCE_OPTIONS, type FindingsSource } from "@/lib/findings";

/** Переключатель источника для раздела «Аномальные посты»: все, постовые L2–L3
 *  или участники действующих устойчивых механических схем аккаунта.
 *  Принадлежит форме фильтров (атрибут form) и отправляет её сам. */
export function SourceFilter({ form, value }: { form: string; value: FindingsSource }) {
  return <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
    <fieldset data-testid="findings-source-filter" className="m-0 flex min-w-0 flex-wrap items-center gap-2 border-0 p-0">
      <legend className="sr-only">Источник антинаходок</legend>
      <span className="text-muted-foreground" aria-hidden="true">Источник:</span>
      <div className="bg-muted text-muted-foreground inline-flex max-w-full flex-wrap items-center gap-0.5 rounded-lg p-[3px]">
        {FINDINGS_SOURCE_OPTIONS.map((option) => (
          <label key={option.value} title={option.title} className="relative m-0 cursor-pointer">
            <input
              type="radio"
              name="source"
              value={option.value}
              form={form}
              defaultChecked={option.value === value}
              className="peer sr-only"
              onChange={() => (document.getElementById(form) as HTMLFormElement | null)?.requestSubmit()}
            />
            <span className="text-foreground/75 hover:text-foreground peer-checked:bg-background peer-checked:text-foreground peer-focus-visible:ring-ring/50 inline-flex h-7 items-center rounded-md px-2.5 text-xs font-medium whitespace-nowrap transition-colors peer-checked:shadow-sm peer-focus-visible:ring-[3px]">
              {option.label}
            </span>
          </label>
        ))}
      </div>
    </fieldset>
    <MethodNote title="Источник антинаходок">
      «Все» — посты с выраженной аномалией на уровне самого поста (L2–L3) и посты, входящие в действующие
      устойчивые механические схемы аккаунта. «Постовые (L2–L3)» оставляют только выраженные постовые сигналы;
      «По схеме аккаунта» показывают посты из устойчивых находок аккаунта, включая посты с уровнем 0–1.
      Это статистическая необычность, а не доказательство нарушений.
    </MethodNote>
  </div>;
}
