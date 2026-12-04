/** Разделы верхнего меню. Лежат отдельно от шапки, потому что список нужен и
 *  клиентской шапке, и серверной заглушке — а через границу клиента можно
 *  передавать только компоненты, но не обычные значения. */
export const NAV_LINKS = [
  { href: "/review", label: "Обзор" },
  { href: "/findings", label: "Находки" },
  { href: "/compare", label: "Сравнение" },
  // Прогноз М-Рейтинга и наш рейтинг — по всем площадкам сразу: параметр площадки не передаётся.
  { href: "/rating", label: "Рейтинг", platformless: true },
  // Методология одна на все площадки: параметр площадки ей не передаётся.
  { href: "/methodology", label: "Методология", platformless: true },
  // Служебный раздел: на широком экране — значок справа, в мобильном меню — текст.
  { href: "/manage", label: "Управление", utility: true, platformless: true },
] as const;

export const MANAGE_LINK = NAV_LINKS[NAV_LINKS.length - 1];
