# База закреплена digest-ом: тег node:24-bookworm-slim подвижен, digest — нет.
FROM node:24-bookworm-slim@sha256:2fe369e969550cde8e867afc3fe370b260140cab4a23d467074295b42163d553 AS build
RUN npm install --global pnpm@11.19.0
WORKDIR /app/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN --mount=type=cache,target=/pnpm/store pnpm install --frozen-lockfile --store-dir=/pnpm/store
COPY frontend ./
COPY contracts /app/contracts
ENV NEXT_TELEMETRY_DISABLED=1
RUN pnpm build

FROM node:24-bookworm-slim@sha256:2fe369e969550cde8e867afc3fe370b260140cab4a23d467074295b42163d553
# Digest фиксирует исходный слой, security-обновления Debian накатываются при
# сборке, а пакетный менеджер npm/corepack удаляется: в рантайме работает только
# node frontend/server.js.
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
           /usr/local/lib/node_modules/npm \
           /usr/local/lib/node_modules/corepack \
           /usr/local/bin/npm \
           /usr/local/bin/npx \
           /usr/local/bin/corepack
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
COPY --chown=node:node --from=build /app/frontend/.next/standalone ./
COPY --chown=node:node --from=build /app/frontend/.next/static ./frontend/.next/static
COPY --chown=node:node --from=build /app/frontend/public ./frontend/public
RUN mkdir -p /app/frontend/.next/cache && chown -R node:node /app
# Образ node несёт непривилегированного пользователя node (uid 1000).
USER node
CMD ["node", "frontend/server.js"]
