# Repository Guidelines

## Coding Workflow

For implementation, bug fixes, and refactoring, automatically apply the Ponytail plugin. Start with `engineering-suite-ponytail:entry-ponytail` and follow its routing for the task.

When debugging a configuration or integration issue, reproduce it with the exact runtime values and the normal application entry point. After a fix, verify the affected flow end to end when possible and state any step that remains unverified.

## Project Structure & Module Organization

The repository contains two sibling applications. `web/` is a CRA/CRACO React frontend with source in `web/src/`, static assets in `web/public/`, and `index.module.less` styles beside components. `server/` is a Python FastAPI service run by Uvicorn. Its package lives in `server/src/rag_aigc_demo/` and handles RTC sessions, the allowlisted VoiceChat actions, and the RAG/LLM callback. Add AIGC definitions under `server/scenes/<scene-id>.json` using `default.json` as the schema example. The root `package.json` orchestrates both applications. Keep generated builds, coverage, logs, virtual environments, and Python bytecode out of commits.

## Build, Test, and Development Commands

- Use Node.js 22 and Yarn 1.22.22. Run `yarn install --frozen-lockfile` and `yarn --cwd web install --frozen-lockfile` for the root and frontend dependencies.
- Run `uv --directory server sync --locked` for backend dependencies. The backend requires Python 3.14 or later.
- Configure the RTC and VoiceChat credentials in the root `.env.local`, then run `yarn dev` to start both applications. Run `uv --directory server run rag-aigc-demo` or `yarn --cwd web start` to start each application independently.
- `yarn --cwd web build` creates the production frontend bundle.
- `yarn --cwd web eslint`, `stylelint`, and `prettier` apply frontend checks and fixes; review their rewrites before committing.

## Coding Style & Naming Conventions

Frontend TypeScript is strict. Follow `web/.prettierrc` with two spaces, single quotes, semicolons, 100-column lines, and ES5 trailing commas. Use PascalCase for React component directories and types, camelCase for functions and variables, `use...` for hooks, and `UPPER_SNAKE_CASE` for constants. Keep `.tsx` and its `.module.less` file together. Follow the existing Python style in the server package, with four-space indentation and snake_case for functions and variables. Keep scene keys and OpenAPI field casing unchanged.

## Testing Guidelines

Run `yarn --cwd web test --runInBand` for Jest through CRACO. Colocate frontend tests with the behavior they cover and name them `*.test.js` or `*.test.ts`. The Python backend has no configured automated test command. Use `GET /health` to verify startup and validate affected API behavior when changing session isolation or proxy validation. Add regression coverage for changed session isolation, proxy validation, API-client, or Redux-state behavior. No numeric coverage threshold is configured.

## Commit & Pull Request Guidelines

Recent history uses concise Conventional Commit prefixes such as `feat:`, `fix:`, `docs:`, and `chore:`. Prefer an imperative summary; add a scope when useful, for example `fix(server): reject partial credentials`. Pull requests should explain affected flows, list validation commands, call out environment or scene-schema changes, link the relevant issue, and include screenshots for visible UI changes.

## Security & Configuration

Create a root `.env.local` for server credentials using the fields in `README.md`. Create `web/.env.local` for frontend overrides when needed. Keep App Keys, AK/SK pairs, tokens, and third-party credentials out of commits. Reference server secrets from scene JSON as `${ENV_NAME}`. Follow `SECURITY.md` to report vulnerabilities privately.
