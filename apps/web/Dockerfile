FROM node:22-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
# Baked into the client bundle: the browser calls the API directly.
ARG NEXT_PUBLIC_API_URL=http://localhost:8001
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL
# "1" hides the benchmark pages, for a public server (AGENTEVAL_HOSTED).
ARG NEXT_PUBLIC_HOSTED=
ENV NEXT_PUBLIC_HOSTED=$NEXT_PUBLIC_HOSTED
RUN npm run build

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production
COPY --from=build /app ./
EXPOSE 3000
CMD ["npm", "start"]
