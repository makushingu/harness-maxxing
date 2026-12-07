FROM node:22-bookworm-slim

WORKDIR /app
COPY web/package.json web/package-lock.json ./
RUN npm ci

EXPOSE 5173
