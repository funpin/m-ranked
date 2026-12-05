"use client";

import { useEffect, useState } from "react";
import Link from "@/components/native-link";
import { cn } from "@/lib/utils";

const PUBLIC_SECTIONS = [
  { href: "/rating", label: "Прогноз М-Рейтинга" },
  { href: "/rating/own", label: "Наш рейтинг" },
] as const;

const CLEAN_SECTION = { href: "/rating/clean", label: "М-Рейтинг без накрутки" } as const;

export type RatingTabHref = "/rating" | "/rating/own" | "/rating/clean";

/** Разделы «Рейтинга». Третья вкладка («М-Рейтинг без накрутки») открывается только
 *  авторизованным пользователям и никогда не попадает в кэшируемый HTML публичных страниц. */
export function RatingTabs({ active, initialShowClean = false }: { active: RatingTabHref; initialShowClean?: boolean }) {
  const [showClean, setShowClean] = useState(initialShowClean || active === "/rating/clean");

  useEffect(() => {
    if (initialShowClean || active === "/rating/clean") return;
    let cancelled = false;
    fetch("/manage/session", { credentials: "same-origin", cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((data: { signedIn?: boolean } | null) => {
        if (!cancelled && data?.signedIn === true) setShowClean(true);
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [active, initialShowClean]);

  const sections = showClean ? [...PUBLIC_SECTIONS, CLEAN_SECTION] : PUBLIC_SECTIONS;

  return <nav aria-label="Раздел рейтинга" data-testid="rating-tabs"
    className={cn(
      "bg-muted text-muted-foreground mb-5 inline-grid w-full max-w-full rounded-lg p-[3px] sm:w-auto",
      showClean ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-2",
    )}>
    {sections.map((section) => <Link key={section.href} href={section.href} prefetch={false}
      aria-current={section.href === active ? "page" : undefined}
      className={cn("rounded-md px-3 py-1 text-center text-sm font-medium whitespace-nowrap transition-colors",
        section.href === active ? "bg-background text-foreground shadow-sm" : "hover:text-foreground")}>
      {section.label}
    </Link>)}
  </nav>;
}
