"use client";

import dynamic from "next/dynamic";
import type { ComponentProps } from "react";
import type { AccountMorePublications as MorePublications } from "@/components/account-more-publications";

// Кнопка «Показать ещё 100» стоит в самом низу таблицы публикаций: клиентский
// код догрузки и дубль строки таблицы не нужны в первой загрузке страницы
// аккаунта и приезжают отдельным куском.
const AccountMorePublicationsClient = dynamic(
  () => import("@/components/account-more-publications").then((module) => module.AccountMorePublications),
  { ssr: false },
);

export function AccountMorePublications(props: ComponentProps<typeof MorePublications>) {
  return <AccountMorePublicationsClient {...props} />;
}
