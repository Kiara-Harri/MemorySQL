# MemoryAuth — Full System Component Diagram

> Phase 1 — 2026-05-04. Covers the complete system: the existing `memorysql` memory layer plus the new `memoryauth` security and authentication layer. Source of truth: `docs/security_plan.md` Sections 2, 3, 5, 7.
>
> The three-layer defence chain is the architectural commitment of this project. Each layer is independently sufficient if the others fail. The diagram makes all three layers and their boundaries explicit so a reviewer can trace how a user identity travels from an OAuth callback all the way to a scoped Postgres row.

---

## Legend

- **Solid box** = v1 core component.
- **Dashed box** = v1.5 deferred component (built after v1, not a restructuring risk).
- **Bold blue border** = external system (GitHub OAuth — zero coupling on our side).
- **Purple border** = Postgres database (single shared DB for both schemas).
- **Green border** = public API surface (what the application code calls).
- Arrow direction = call / data flow direction. Labels describe what is passed.

---

## Full system diagram

```mermaid
flowchart TB
    %% -----------------------------------------------------------------------
    %% EXTERNAL: GitHub OAuth provider
    %% -----------------------------------------------------------------------
    subgraph GITHUB["[EXTERNAL] GitHub OAuth"]
        direction TB
        GHAuth["github.com/login/oauth/authorize\n(redirect with client_id + state)"]
        GHToken["github.com/login/oauth/access_token\n(code → access_token exchange)"]
        GHProfile["api.github.com/user + /user/emails\n(fetch user identity)"]
    end

    %% -----------------------------------------------------------------------
    %% LAYER 1: Authentication layer (memoryauth.auth)
    %% -----------------------------------------------------------------------
    subgraph AUTHLAYER["Layer 1 — Authentication (memoryauth.auth)"]
        direction TB
        LoginURL["auth.create_login_url(state)\nGenerates GitHub authorisation URL\nwith CSRF state token"]
        Callback["auth.handle_callback(code, state, expected_state)\nVerifies CSRF state\nExchanges code → access_token\nFetches GitHub user profile\nUpserts users + external_identities\nReturns verified User object"]
        TokenIssue["auth.create_session_token(user_id)\nIssues our own HS256 JWT\n(sub=user_id, exp=7d)\nNOT GitHub's token"]
        TokenVerify["auth.verify_session_token(token)\nVerifies signature + expiry\nReturns claims dict\nRaises on tamper / expiry"]
    end

    %% -----------------------------------------------------------------------
    %% LAYER 2: Application middleware (JWT verification)
    %% -----------------------------------------------------------------------
    subgraph MIDDLEWARELAYER["Layer 2 — Application Middleware (JWT verification)"]
        direction TB
        FastAPIHelper["extras/fastapi\nget_current_user_dependency\n(drop-in FastAPI Depends)\nExtracts + verifies JWT from cookie\nReturns User object"]
        FlaskHelper["extras/flask\nlogin_required_decorator\n(drop-in Flask decorator)\nSame verification, Flask idiom"]
        MiddlewareNote["user_id extracted from SIGNED claims\nNever from caller-supplied data\nTampered JWT -> 401 Unauthorized"]
    end

    %% -----------------------------------------------------------------------
    %% BRIDGE: ScopedMemory wrapper (memoryauth.memory)
    %% -----------------------------------------------------------------------
    subgraph SCOPEDLAYER["ScopedMemory bridge (memoryauth.memory)"]
        direction TB
        ScopedMemory["ScopedMemory(memory, user)\nContext-binding wrapper\nBinds a verified User to the memorysql API\nEvery method pre-scoped to user.id\nCross-user call is structurally impossible\nthrough this object"]
    end

    %% -----------------------------------------------------------------------
    %% Users module (memoryauth.users)
    %% -----------------------------------------------------------------------
    subgraph USERSMOD["User CRUD (memoryauth.users)"]
        direction TB
        GetById["users.get_by_id(user_id) -> User | None"]
        Upsert["users.upsert_by_external_id(\n  provider, external_id, email, name\n) -> User"]
        DeleteUser["users.delete(user_id) -> None\n[v1.5] cascades all owned data"]
    end

    %% -----------------------------------------------------------------------
    %% EXISTING: memorysql public API (unchanged)
    %% -----------------------------------------------------------------------
    subgraph MEMAPI["Existing memorysql public API (memorysql.api — unchanged)"]
        direction TB
        AddMessage["add_message(session_id, role, content)"]
        AddMemory["add_memory(user_id, content, memory_type, ...)"]
        Retrieve["retrieve(query, user_id, mode, top_k,\nsemantic_weight, recency_weight)"]
        Touch["touch(memory_id)"]
        EndSession["end_session(session_id)"]
        Consolidate["consolidate(user_id) [v1.5]"]
        Evict["evict() [v1.5]"]
    end

    %% -----------------------------------------------------------------------
    %% APPLICATION CODE (user owns this)
    %% -----------------------------------------------------------------------
    subgraph APPCODE["Application code (user owns this)"]
        direction TB
        AppRoute["Protected route handler\n(FastAPI / Flask / Django / any)"]
        AppLogic["App business logic\n(calls ScopedMemory methods)"]
    end

    %% -----------------------------------------------------------------------
    %% LAYER 3: Database — both schemas in one Postgres instance
    %% -----------------------------------------------------------------------
    subgraph DB["Layer 3 — Postgres + pgvector (single shared database)"]
        direction TB

        subgraph AUTHSCHEMA["Auth schema (new — memoryauth migration)"]
            direction TB
            UsersT[("users\nid UUID PK\nemail, name, created_at\nlast_login_at")]
            ExtIdT[("external_identities\nid UUID PK\nuser_id UUID FK -> users(id)\nprovider, external_id\nUNIQUE(provider, external_id)")]
            AuditT[("audit_log [v1.5]\nid UUID PK\nuser_id UUID FK -> users ON DELETE SET NULL\naction, target_type, target_id\nmetadata JSONB, occurred_at")]
        end

        subgraph MEMSCHEMA["Memory schema (existing — modified FKs only)"]
            direction TB
            SessionsT[("sessions\nid UUID PK\nuser_id UUID FK -> users(id)  [was TEXT]\nstarted_at, ended_at, summary")]
            MessagesT[("messages\nid UUID PK\nsession_id UUID FK -> sessions(id)\nrole, content, created_at")]
            MemoriesT[("memories\nid UUID PK\nuser_id UUID FK -> users(id)  [was TEXT]\ncontent, memory_type\nembedding vector(1024) + HNSW\nembedding_model, created_at\nlast_accessed_at, access_count\nconsolidated_into_id, confidence")]
            DeletedT[("deleted_memories\naudit table — evicted rows\nid UUID, user_id UUID\ndeleted_at, deletion_reason")]
        end

        FKNOTE["FK enforcement guarantee:\nINSERT memories WHERE user_id NOT IN users(id)\n-> Postgres REJECTS\nWHERE user_id = ? can ONLY match\nrows owned by that user\nCross-user leak is structurally impossible"]
    end

    %% -----------------------------------------------------------------------
    %% FLOW: OAuth login path
    %% -----------------------------------------------------------------------
    AppRoute -->|"1. unauthenticated request"| LoginURL
    LoginURL -->|"2. redirect to GitHub\nwith client_id + state"| GHAuth
    GHAuth -->|"3. user approves\nGitHub sends code + state\nto callback URL"| Callback
    Callback -->|"4. exchange code"| GHToken
    GHToken -->|"5. access_token"| Callback
    Callback -->|"6. fetch identity"| GHProfile
    GHProfile -->|"7. user profile + email"| Callback
    Callback -->|"8. upsert user"| Upsert
    Upsert -->|"INSERT OR UPDATE"| UsersT
    Upsert -->|"INSERT OR UPDATE"| ExtIdT
    Callback -->|"9. issue our JWT\n(sub=user_id)"| TokenIssue
    TokenIssue -->|"10. set httponly cookie"| AppRoute

    %% -----------------------------------------------------------------------
    %% FLOW: Protected request path (the three-layer defence chain)
    %% -----------------------------------------------------------------------
    AppRoute -->|"[LAYER 1] authenticated request\ncookie contains our JWT"| FastAPIHelper
    AppRoute -->|"[LAYER 1] OR via Flask helper"| FlaskHelper
    FastAPIHelper -->|"[LAYER 2] verify_session_token\nraises on tamper/expiry"| TokenVerify
    FlaskHelper -->|"[LAYER 2] verify_session_token\nraises on tamper/expiry"| TokenVerify
    TokenVerify -->|"[LAYER 2] verified claims\nuser_id extracted from\nSIGNED sub claim"| GetById
    GetById -->|"SELECT FROM users"| UsersT
    GetById -->|"[LAYER 2] verified User object\n(only source of truth for user_id)"| AppLogic

    %% -----------------------------------------------------------------------
    %% FLOW: ScopedMemory as bridge to memorysql
    %% -----------------------------------------------------------------------
    AppLogic -->|"[BRIDGE] ScopedMemory(memory, user)\nuser.id bound at construction"| ScopedMemory
    ScopedMemory -->|"[LAYER 3] retrieve(user_id=user.id, ...)"| Retrieve
    ScopedMemory -->|"[LAYER 3] add_memory(user_id=user.id, ...)"| AddMemory
    ScopedMemory -->|"[LAYER 3] add_message(session_id, ...)"| AddMessage
    ScopedMemory -->|"[LAYER 3] touch(memory_id)"| Touch
    ScopedMemory -->|"[LAYER 3] end_session(session_id)"| EndSession

    %% memorysql writes to DB (FK enforced at this boundary)
    Retrieve -->|"WHERE user_id = $1\n[LAYER 3 FK check]"| MemoriesT
    AddMemory -->|"INSERT user_id = $1\n[LAYER 3 FK rejects unknown user_id]"| MemoriesT
    AddMessage -->|"INSERT session_id = $1"| MessagesT
    Touch -->|"UPDATE last_accessed_at"| MemoriesT
    EndSession -->|"UPDATE ended_at"| SessionsT
    Consolidate -->|"[v1.5] cluster + merge"| MemoriesT
    Evict -->|"[v1.5] move to audit table"| DeletedT

    %% -----------------------------------------------------------------------
    %% STYLING
    %% -----------------------------------------------------------------------
    classDef ext fill:#cfe2ff,stroke:#0d6efd,stroke-width:2px,color:#000
    classDef layer1 fill:#d1e7dd,stroke:#198754,stroke-width:2px,color:#000
    classDef layer2 fill:#fff3cd,stroke:#fd7e14,stroke-width:2px,color:#000
    classDef bridge fill:#f8d7da,stroke:#dc3545,stroke-width:2.5px,color:#000
    classDef memapi fill:#fff,stroke:#198754,stroke-width:1.5px,color:#000
    classDef db fill:#f3e8ff,stroke:#6f42c1,stroke-width:2px,color:#000
    classDef dbschema fill:#ede7f6,stroke:#6f42c1,stroke-width:1px,color:#000
    classDef app fill:#e8f4fd,stroke:#0d6efd,stroke-width:1.5px,color:#000
    classDef users fill:#d1e7dd,stroke:#198754,stroke-width:1.5px,color:#000
    classDef deferred fill:#fff,stroke:#dc3545,stroke-width:2px,stroke-dasharray:5 5,color:#000
    classDef note fill:#fffbe6,stroke:#aaa,stroke-width:1px,color:#555

    class GHAuth,GHToken,GHProfile ext
    class LoginURL,Callback,TokenIssue,TokenVerify layer1
    class FastAPIHelper,FlaskHelper,MiddlewareNote layer2
    class ScopedMemory bridge
    class GetById,Upsert,DeleteUser users
    class AddMessage,AddMemory,Retrieve,Touch,EndSession memapi
    class Consolidate,Evict deferred
    class UsersT,ExtIdT,SessionsT,MessagesT,MemoriesT,DeletedT db
    class AuditT deferred
    class AppRoute,AppLogic app
    class FKNOTE note
```

---

## Reading this diagram

### The three-layer defence chain

The security guarantee comes from three independently sufficient layers, labelled `[LAYER 1]`, `[LAYER 2]`, and `[LAYER 3]` on arrows throughout the diagram:

| Layer | Component | What it enforces |
|---|---|---|
| **1 — Authentication** | `memoryauth.auth` + GitHub OAuth | The user is who they claim to be. GitHub verifies the identity; we issue our own signed JWT. |
| **2 — Middleware** | `extras/fastapi` or `extras/flask` + `auth.verify_session_token` | The `user_id` reaching the memory layer came from our signed JWT — never from caller-supplied data. A tampered JWT is rejected before any memory operation is attempted. |
| **3 — Database FK** | `memories.user_id UUID FK -> users(id)`, same on `sessions.user_id` | Postgres structurally rejects writes with non-existent users. A `WHERE user_id = ?` query can only match rows owned by that user. Even a bug at layer 2 cannot leak cross-user data — the worst case is "returns nothing." |

### ScopedMemory as the bridge

`ScopedMemory` (red/pink border) is the explicit bridge between the auth layer and the existing `memorysql` API. The application code never calls `memorysql` directly — it calls `ScopedMemory`, which has a `User` object bound at construction time and forwards every method call with `user_id=user.id`. The caller cannot override the user_id because `ScopedMemory` does not expose a `user_id` parameter.

### What the existing memorysql API does not change

The green-bordered `memorysql.api` components are the existing public API, listed here for completeness. `memoryauth` calls into them — it does not replace them. A project already using `memorysql` can add `memoryauth` without touching any existing memory code.

### GitHub OAuth as external dependency

The blue-bordered `GitHub OAuth` subgraph is the only external system this library depends on. The library uses GitHub only to verify identity — it does not store GitHub access tokens and does not call GitHub again after the callback. From that point on, the user is tracked by their internal UUID in our `users` table.

### v1.5 deferred components

Dashed-border components (`audit_log`, `consolidate`, `evict`, `users.delete`) are v1.5 — they are not part of the v1 build but the schema accommodates them without restructuring.

---

## Three-layer defence summary (one-paragraph form)

A request reaches a protected route carrying our signed JWT cookie. **Layer 1** (GitHub OAuth + our JWT issuance) means the identity inside the JWT was created from a GitHub-verified login, not invented by the caller. **Layer 2** (middleware) verifies the JWT signature and expiry before the route handler runs, extracting `user_id` from the signed `sub` claim — caller-supplied user IDs are never accepted. **Layer 3** (Postgres FK) means every `memories.user_id` and `sessions.user_id` is a hard FK to `users(id)`: Postgres rejects writes with non-existent users, and `WHERE user_id = $1` can only ever return rows that belong to that user. The three layers are independent — a failure at any one is caught by the others.
