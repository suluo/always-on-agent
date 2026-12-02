# Runtime Flow

React 19 + `@xyflow/react` (React Flow) + Vite.

The Python server serves a prebuilt copy from `alwayson/static/runtime-flow/`;
Node is only needed when changing this frontend.

```bash
cd web
npm ci
npm run build
```

`npm run dev` serves a standalone dev page at `/` with the same app.
The production build is a library bundle mounted into the existing
`/runtime` page shell:

- `runtime-flow.js`
- `runtime-flow.css`

React Flow's attribution is kept in the canvas.
