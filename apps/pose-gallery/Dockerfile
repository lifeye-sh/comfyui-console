FROM public.ecr.aws/docker/library/node:20-alpine AS build
WORKDIR /app
COPY package.json pnpm-lock.yaml ./
RUN npm install -g pnpm@9.12.0 --registry=https://registry.npmmirror.com && pnpm install --frozen-lockfile
COPY . .
RUN pnpm build
FROM public.ecr.aws/docker/library/nginx:alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html/gallery
