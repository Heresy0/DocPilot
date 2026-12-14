FROM node:24-alpine AS build
WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY tsconfig.json vite.config.ts index.html ./
COPY src ./src
COPY public ./public
RUN npm run build

FROM caddy:2-alpine
COPY --from=build /ui/dist/ /srv/
COPY Caddyfile start.sh /etc/docpilot/
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["/bin/sh", "/etc/docpilot/start.sh"]
