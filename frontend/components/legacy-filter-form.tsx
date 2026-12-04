"use client";

import { useEffect, useRef, useTransition, type ComponentProps } from "react";
import { beginNavigation, navigationTarget, readNavigation } from "@/lib/navigation-pending";
import { useRouter, useSearchParams } from "next/navigation";
import { normalizeDirection, normalizePeriod, normalizePlatform, normalizeSort } from "@/lib/params";
import { useStuck } from "@/components/use-stuck";

/** Hydrates only form interaction; all labels, values and results are SSR. */
export function LegacyFilterForm({ action = "/review", ...props }: ComponentProps<"form">) {
  const form = useRef<HTMLFormElement>(null);
  const query=useSearchParams();
  const router=useRouter();
  const [pending,startTransition]=useTransition();
  useStuck(form);
  useEffect(() => {
    // Browser bfcache restores edited native control properties, while the URL
    // still describes the server-rendered defaults of that history entry.
    let timer: ReturnType<typeof setTimeout> | undefined;
    // HTML history restores persisted native controls after popstate/pageshow.
    const restore = () => { timer = setTimeout(() => {
      form.current?.reset();
      // Chrome can restore a radio's changed checked property after hydration.
      // Read the current URL, which is authoritative for this history entry.
      const platform=normalizePlatform(new URL(location.href).searchParams.getAll("platform"), "all");
      form.current?.querySelectorAll<HTMLInputElement>('input[name="platform"]').forEach((radio) => {radio.checked=radio.value===platform;});
      const period=normalizePeriod(new URL(location.href).searchParams.getAll("period"), "1d");
      form.current?.querySelectorAll<HTMLInputElement>('input[name="period"]').forEach((radio) => {radio.checked=radio.value===period;});
      const address=new URL(location.href);
      const direction=normalizeDirection(address.searchParams.getAll("direction"),normalizeSort(address.searchParams.getAll("sort"),platform));
      form.current?.querySelectorAll<HTMLInputElement>('input[name="direction"]').forEach((radio) => {radio.checked=radio.value===direction;});
    }, 0); };
    const show = (event: PageTransitionEvent) => { if (event.persisted) restore(); };
    if ((performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined)?.type === "back_forward") restore();
    window.addEventListener("pageshow", show);
    window.addEventListener("popstate", restore);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("pageshow", show);
      window.removeEventListener("popstate", restore);
    };
  }, [query]);
  return <form {...props} action={action} aria-busy={pending} ref={form} onSubmit={(event) => {
    // Форма остаётся настоящей: без скриптов браузер отправит её сам и
    // страница перезагрузится, как раньше. Со скриптами тот же адрес
    // открывается клиентским переходом — без перезагрузки и с мгновенным
    // скелетоном вместо белого экрана.
    event.preventDefault();
    const query=new URLSearchParams();
    new FormData(event.currentTarget).forEach((value,key) => {if(typeof value === "string" && value !== "") query.append(key,value);});
    const target=typeof action === "string" ? action : "/";
    const search=query.toString();
    const href=search ? `${target}?${search}` : target;
    if (href === `${location.pathname}${location.search}`) return;
    if (readNavigation() && navigationTarget() === href) return;
    beginNavigation(href);
    startTransition(()=>router.push(href,{scroll:false}));
  }} onChange={(event) => {
    const field = event.target;
    if (field instanceof HTMLSelectElement && field.name === "sort") {
      const platform = normalizePlatform(String(new FormData(event.currentTarget).get("platform") ?? "all"), "all");
      const defaultDirection = normalizeDirection(undefined, normalizeSort(field.value, platform));
      const direction = event.currentTarget.elements.namedItem("direction");
      if (direction instanceof HTMLSelectElement) direction.value = defaultDirection;
      event.currentTarget.querySelectorAll<HTMLInputElement>('input[name="direction"]').forEach(radio => {
        radio.checked = radio.value === defaultDirection;
      });
      event.currentTarget.dispatchEvent(new Event("segments-sync"));
      event.currentTarget.requestSubmit();
    }
    if (field instanceof HTMLInputElement && (field.name === "platform" || field.name === "period" || field.name === "direction") && field.type === "radio") {
      event.currentTarget.requestSubmit();
    }
  }}>{props.children}<span className="sr-only" role="status" hidden={!pending}>Обновляю…</span></form>;
}
