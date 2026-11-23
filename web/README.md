# Subject 74 web UI

Next.js 16 + React 19 + Tailwind 4 client for the Subject 74 API. See the [main README](../README.md).

```bash
pnpm install   # also copies the pdf.js runtime (worker, wasm decoders, fonts) into public/pdfjs
pnpm dev       # http://localhost:3500
```

The API URL is set at build time with `NEXT_PUBLIC_SUBJECT74_API` (default `http://127.0.0.1:8100`).
See `.env.example`.
