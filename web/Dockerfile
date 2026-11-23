# syntax=docker/dockerfile:1.7
# Subject 74 web UI (Next.js). The browser talks to the API directly, so its public URL is baked in
# at build time: docker build --build-arg NEXT_PUBLIC_SUBJECT74_API=https://api.example.com web

FROM node:24.14.0-bookworm-slim AS deps
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:$PATH \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0
RUN corepack enable
WORKDIR /web
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
# `postinstall` copies the pdf.js runtime into public/pdfjs.
COPY scripts ./scripts
RUN --mount=type=cache,id=pnpm,target=/pnpm/store \
    pnpm install --frozen-lockfile

FROM deps AS build
COPY . .
ARG NEXT_PUBLIC_SUBJECT74_API=http://localhost:8100
ENV NEXT_PUBLIC_SUBJECT74_API=$NEXT_PUBLIC_SUBJECT74_API \
    NEXT_TELEMETRY_DISABLED=1
RUN pnpm build \
    && pnpm prune --prod --ignore-scripts

FROM node:24.14.0-bookworm-slim
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1
WORKDIR /web
COPY --from=build --chown=node:node /web/package.json /web/next.config.ts ./
COPY --from=build --chown=node:node /web/node_modules ./node_modules
COPY --from=build --chown=node:node /web/public ./public
COPY --from=build --chown=node:node /web/.next ./.next
USER node
EXPOSE 3500
CMD ["node_modules/.bin/next", "start", "-p", "3500"]
