-- Hakoniwa clean open-source initial schema baseline
-- Generated from schema-only DDL (no personal seed rows).

--
-- PostgreSQL database dump
--



SET statement_timeout = 0;
SET lock_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm;


--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--



--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--



--
-- Name: bump_goal_sync_revision(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.bump_goal_sync_revision() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF ROW(NEW.title,NEW.area,NEW.measure,NEW.target_date,NEW.status,NEW.why)
     IS DISTINCT FROM ROW(OLD.title,OLD.area,OLD.measure,OLD.target_date,OLD.status,OLD.why) THEN
    NEW.sync_revision := OLD.sync_revision + 1;
    NEW.sync_state := 'pending';
    NEW.sync_tries := 0;
  END IF;
  RETURN NEW;
END $$;


--
-- Name: events_notify(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.events_notify() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  PERFORM pg_notify('alife_events', json_build_object('id', NEW.id, 'source', NEW.source, 'kind', NEW.kind, 'status', NEW.status, 'urgency', NEW.urgency)::text);
  RETURN NEW;
END $$;


--
-- Name: goal_on_hold(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.goal_on_hold(concern_key text) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
    SELECT EXISTS (SELECT 1 FROM goals WHERE status='暂停' AND split_part(concern_key,':',1)='goal'
                   AND id::text=split_part(concern_key,':',2))
$$;


--
-- Name: hakoniwa_invalidate_journal_rag_embeddings(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.hakoniwa_invalidate_journal_rag_embeddings() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.body IS DISTINCT FROM OLD.body OR NEW.tags IS DISTINCT FROM OLD.tags THEN
        DELETE FROM journal_rag_embeddings WHERE journal_id = OLD.id;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: hakoniwa_invalidate_portrait_embeddings(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.hakoniwa_invalidate_portrait_embeddings() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status <> 'confirmed'
       OR NEW.text IS DISTINCT FROM OLD.text
       OR NEW.facet IS DISTINCT FROM OLD.facet THEN
        DELETE FROM portrait_embeddings WHERE portrait_id = OLD.id;
    ELSE
        IF OLD.share IS TRUE AND NEW.share IS FALSE THEN
            DELETE FROM portrait_embeddings WHERE portrait_id = OLD.id AND model LIKE '%::shared';
        END IF;
        IF NEW.quotes IS DISTINCT FROM OLD.quotes THEN
            DELETE FROM portrait_embeddings WHERE portrait_id = OLD.id AND model NOT LIKE '%::shared';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: hakoniwa_invalidate_search_watermark(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.hakoniwa_invalidate_search_watermark() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF current_setting('hakoniwa.search_indexing', true) IS DISTINCT FROM TG_ARGV[0] THEN
        DELETE FROM search_index_watermark WHERE entity_kind = TG_ARGV[0];
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: quotas_touch_checked(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.quotas_touch_checked() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  IF coalesce(current_setting('hakoniwa.collecting', true), '') = 'on' THEN
    RETURN NEW;
  END IF;
  IF NEW.checked_at IS NOT DISTINCT FROM OLD.checked_at THEN
    NEW.checked_at := now();
  END IF;
  RETURN NEW;
END $$;


--
-- Name: sync_manual_subscription_anchor_day(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.sync_manual_subscription_anchor_day() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.anchor_day IS NULL AND NEW.next_renewal IS NOT NULL THEN
            NEW.anchor_day := EXTRACT(DAY FROM NEW.next_renewal)::smallint;
        END IF;
    ELSIF TG_OP = 'UPDATE' THEN
        IF NEW.next_renewal IS NULL AND NEW.anchor_day IS NOT DISTINCT FROM OLD.anchor_day THEN
            NEW.anchor_day := NULL;
        ELSIF NEW.anchor_day IS NULL AND NEW.next_renewal IS NOT NULL THEN
            NEW.anchor_day := COALESCE(OLD.anchor_day, EXTRACT(DAY FROM NEW.next_renewal)::smallint);
        END IF;
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: transactions_book_sync(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.transactions_book_sync() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.book IS NULL THEN
        NEW.book := CASE WHEN NEW.owner = '公司' THEN '合伙卡牌' ELSE '个人收支' END;
        NEW.book_by := 'pending';
    ELSIF TG_OP = 'UPDATE'
          AND NEW.owner IS DISTINCT FROM OLD.owner
          AND NEW.book IS NOT DISTINCT FROM OLD.book
          AND (NEW.book IN ('合伙卡牌', '自营生意')) <> (NEW.owner = '公司') THEN
        -- 只改了个人 / 公司：账本跟着走，细分等 reconcile
        NEW.book := CASE WHEN NEW.owner = '公司' THEN '合伙卡牌' ELSE '个人收支' END;
        NEW.book_by := 'pending';
    END IF;
    NEW.owner := CASE WHEN NEW.book IN ('合伙卡牌', '自营生意') THEN '公司' ELSE '个人' END;
    RETURN NEW;
END
$$;


--
-- Name: voice_chunks_on_recording_delete(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.voice_chunks_on_recording_delete() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    DELETE FROM voice_chunks WHERE chunk_id = OLD.client_id;
    RETURN OLD;
END
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.accounts (
    id bigint NOT NULL,
    name text NOT NULL,
    kind text DEFAULT '银行'::text NOT NULL,
    owner text DEFAULT '个人'::text NOT NULL,
    currency text DEFAULT 'JPY'::text NOT NULL,
    balance numeric,
    balance_date date,
    archived boolean DEFAULT false NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT accounts_currency_check CHECK ((currency = ANY (ARRAY['JPY'::text, 'CNY'::text, 'USD'::text, 'EUR'::text, 'HKD'::text]))),
    CONSTRAINT accounts_kind_check CHECK ((kind = ANY (ARRAY['银行'::text, '信用卡'::text, '电子钱包'::text, '现金'::text, '投资'::text, '公户'::text, '其他'::text]))),
    CONSTRAINT accounts_name_check CHECK (((char_length(name) >= 1) AND (char_length(name) <= 120))),
    CONSTRAINT accounts_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text])))
);


--
-- Name: accounts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.accounts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: accounts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.accounts_id_seq OWNED BY public.accounts.id;


--
-- Name: adhd_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.adhd_sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    kind text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    title_sealed text DEFAULT ''::text NOT NULL,
    target_at timestamp with time zone,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    ended_at timestamp with time zone,
    meta_sealed text DEFAULT ''::text NOT NULL,
    resume_note_sealed text DEFAULT ''::text NOT NULL,
    revision bigint DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT adhd_sessions_kind_check CHECK ((kind = ANY (ARRAY['body_doubling'::text, 'departure'::text, 'wind_down'::text, 'micro_ignition'::text]))),
    CONSTRAINT adhd_sessions_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'completed'::text, 'cancelled'::text])))
);


--
-- Name: ai_resource_reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_resource_reviews (
    session_id text NOT NULL,
    agent text NOT NULL,
    model text NOT NULL,
    work text NOT NULL,
    accepted boolean NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL
);


--
-- Name: api_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.api_keys (
    id bigint NOT NULL,
    name text NOT NULL,
    key_hash text NOT NULL,
    scopes text[] NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT api_keys_name_check CHECK ((name ~ '^[a-z][a-z0-9-]{1,40}$'::text)),
    CONSTRAINT api_keys_scopes_check CHECK (((scopes <@ ARRAY['read'::text, 'write'::text, 'sealed'::text, 'mail'::text, 'nijika'::text, 'together'::text, 'agent_chat'::text, 'collab_letter'::text, 'home_voice'::text]) OR ((scopes = ARRAY['private_ai'::text]) AND (name = ANY (ARRAY['chatgpt'::text, 'muse'::text]))) OR ((scopes = ARRAY['kettu_studio'::text]) AND (name = 'kettu-studio'::text))))
);


--
-- Name: api_keys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.api_keys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: api_keys_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.api_keys_id_seq OWNED BY public.api_keys.id;


--
-- Name: app_insights; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_insights (
    app_id text NOT NULL,
    line text DEFAULT ''::text NOT NULL,
    options jsonb DEFAULT '[]'::jsonb NOT NULL,
    data_fingerprint text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: atelier_images; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.atelier_images (
    id bigint NOT NULL,
    version_id bigint,
    role text DEFAULT 'result'::text NOT NULL,
    content_type text NOT NULL,
    image bytea,
    thumb bytea,
    width integer DEFAULT 0 NOT NULL,
    height integer DEFAULT 0 NOT NULL,
    nbytes integer DEFAULT 0 NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    sent_size text DEFAULT ''::text NOT NULL,
    elapsed_ms integer,
    usage jsonb,
    starred_at timestamp with time zone,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    picks text DEFAULT ''::text NOT NULL,
    prompt text DEFAULT ''::text NOT NULL,
    gallery_media_id bigint,
    blob_key text,
    thumb_blob_key text,
    archived_at timestamp with time zone,
    lyric_side text DEFAULT ''::text CONSTRAINT atelier_images_subject_side_not_null NOT NULL,
    lyric_box text DEFAULT ''::text NOT NULL,
    rating smallint DEFAULT 0 NOT NULL,
    rated_at timestamp with time zone,
    defect_tags text[] DEFAULT '{}'::text[] NOT NULL,
    taste_tags text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT atelier_images_rating_check CHECK (((rating >= 0) AND (rating <= 5)))
);


--
-- Name: atelier_images_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.atelier_images_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: atelier_images_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.atelier_images_id_seq OWNED BY public.atelier_images.id;


--
-- Name: atelier_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.atelier_jobs (
    id bigint NOT NULL,
    version_id bigint NOT NULL,
    want integer DEFAULT 1 NOT NULL,
    done integer DEFAULT 0 NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    purpose text DEFAULT 'image.atelier'::text NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    note text DEFAULT ''::text NOT NULL,
    request_started_at timestamp with time zone,
    last_image_id bigint,
    client_token text
);


--
-- Name: atelier_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.atelier_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: atelier_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.atelier_jobs_id_seq OWNED BY public.atelier_jobs.id;


--
-- Name: atelier_materials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.atelier_materials (
    id bigint NOT NULL,
    segment text NOT NULL,
    name text NOT NULL,
    body text NOT NULL,
    used_count integer DEFAULT 0 NOT NULL,
    last_used_at timestamp with time zone,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: atelier_materials_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.atelier_materials_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: atelier_materials_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.atelier_materials_id_seq OWNED BY public.atelier_materials.id;


--
-- Name: atelier_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.atelier_versions (
    id bigint NOT NULL,
    work_id bigint NOT NULL,
    parent_id bigint,
    segments text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    change text DEFAULT ''::text NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    song_art_idea text DEFAULT ''::text NOT NULL
);


--
-- Name: atelier_versions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.atelier_versions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: atelier_versions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.atelier_versions_id_seq OWNED BY public.atelier_versions.id;


--
-- Name: atelier_works; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.atelier_works (
    id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    author text DEFAULT ''::text NOT NULL,
    cover_id bigint,
    archived_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: atelier_works_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.atelier_works_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: atelier_works_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.atelier_works_id_seq OWNED BY public.atelier_works.id;


--
-- Name: attention_rules; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.attention_rules (
    id bigint NOT NULL,
    rule_key text NOT NULL,
    kind text NOT NULL,
    scope text DEFAULT 'all'::text NOT NULL,
    sender_domain text DEFAULT ''::text NOT NULL,
    sender_email text DEFAULT ''::text NOT NULL,
    list_id text DEFAULT ''::text NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    event_kind text DEFAULT ''::text NOT NULL,
    keyword text DEFAULT ''::text NOT NULL,
    shadow boolean DEFAULT false NOT NULL,
    first_hit_at timestamp with time zone,
    first_hit_notified boolean DEFAULT false NOT NULL,
    source_fact_id bigint,
    note text DEFAULT ''::text NOT NULL,
    active boolean DEFAULT true NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT attention_rules_kind_check CHECK ((kind = ANY (ARRAY['mute'::text, 'allow'::text, 'quiet'::text]))),
    CONSTRAINT attention_rules_scope_check CHECK ((scope = ANY (ARRAY['mail'::text, 'event'::text, 'push'::text, 'all'::text])))
);


--
-- Name: attention_rules_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.attention_rules_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: attention_rules_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.attention_rules_id_seq OWNED BY public.attention_rules.id;


--
-- Name: audit_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_log (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    action text NOT NULL,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    result jsonb DEFAULT '{}'::jsonb NOT NULL,
    ok boolean DEFAULT true NOT NULL
);


--
-- Name: audit_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.audit_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: audit_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.audit_log_id_seq OWNED BY public.audit_log.id;


--
-- Name: auth_challenges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auth_challenges (
    id text NOT NULL,
    challenge bytea NOT NULL,
    kind text NOT NULL,
    invite_id bigint,
    expires_at timestamp with time zone NOT NULL,
    CONSTRAINT auth_challenges_kind_check CHECK ((kind = ANY (ARRAY['register'::text, 'login'::text])))
);


--
-- Name: backfill_docs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.backfill_docs (
    id bigint NOT NULL,
    source text NOT NULL,
    ref text NOT NULL,
    kind text NOT NULL,
    on_date date,
    title text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    tags text DEFAULT ''::text NOT NULL,
    meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    sha256 text NOT NULL,
    applied jsonb,
    extracted jsonb,
    extract_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT backfill_docs_kind_check CHECK ((kind = ANY (ARRAY['diary'::text, 'essay'::text, 'note'::text, 'excerpt'::text, 'chat'::text])))
);


--
-- Name: backfill_docs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.backfill_docs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: backfill_docs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.backfill_docs_id_seq OWNED BY public.backfill_docs.id;


--
-- Name: balance_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.balance_snapshots (
    id bigint NOT NULL,
    account_id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    balance numeric NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: balance_snapshots_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.balance_snapshots_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: balance_snapshots_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.balance_snapshots_id_seq OWNED BY public.balance_snapshots.id;


--
-- Name: book_bookmarks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_bookmarks (
    id bigint NOT NULL,
    book_id bigint NOT NULL,
    cfi text NOT NULL,
    fraction double precision DEFAULT 0 NOT NULL,
    chapter_title text DEFAULT ''::text NOT NULL,
    excerpt text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: book_bookmarks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.book_bookmarks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: book_bookmarks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.book_bookmarks_id_seq OWNED BY public.book_bookmarks.id;


--
-- Name: book_chapter_artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_chapter_artifacts (
    book_id bigint NOT NULL,
    chapter_index integer NOT NULL,
    section_href text DEFAULT ''::text NOT NULL,
    chapter_title text DEFAULT ''::text NOT NULL,
    content_hash text DEFAULT ''::text NOT NULL,
    char_count integer DEFAULT 0 NOT NULL,
    lexical_json text DEFAULT '{}'::text NOT NULL,
    semantic_json text DEFAULT '{}'::text NOT NULL,
    digest_json text DEFAULT '{}'::text NOT NULL,
    lexical_version integer DEFAULT 0 NOT NULL,
    semantic_version integer DEFAULT 0 NOT NULL,
    model_used text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    is_content boolean DEFAULT true NOT NULL,
    paragraphs_json text DEFAULT '[]'::text NOT NULL,
    explained_cache_json text DEFAULT '{}'::text NOT NULL
);


--
-- Name: book_compilations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_compilations (
    book_id bigint NOT NULL,
    content_sha256 text DEFAULT ''::text NOT NULL,
    language text DEFAULT ''::text NOT NULL,
    genre text DEFAULT 'general'::text NOT NULL,
    spoiler_sensitive boolean DEFAULT true NOT NULL,
    chapter_count integer DEFAULT 0 NOT NULL,
    lexical_ready_chapters integer DEFAULT 0 NOT NULL,
    deep_ready_chapters integer DEFAULT 0 NOT NULL,
    priority_chapter integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'idle'::text NOT NULL,
    ai_enabled boolean DEFAULT true NOT NULL,
    structure_json text DEFAULT '{}'::text NOT NULL,
    compiler_version integer DEFAULT 1 NOT NULL,
    model_fast text DEFAULT ''::text NOT NULL,
    model_deep text DEFAULT ''::text NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: book_compile_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_compile_jobs (
    id bigint NOT NULL,
    book_id bigint NOT NULL,
    chapter_index integer DEFAULT '-1'::integer NOT NULL,
    stage text NOT NULL,
    priority integer DEFAULT 50 NOT NULL,
    state text DEFAULT 'queued'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    queued_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone
);


--
-- Name: book_compile_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.book_compile_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: book_compile_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.book_compile_jobs_id_seq OWNED BY public.book_compile_jobs.id;


--
-- Name: book_downloads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_downloads (
    id bigint NOT NULL,
    zlib_ref text DEFAULT ''::text NOT NULL,
    title text NOT NULL,
    authors text DEFAULT ''::text NOT NULL,
    extension text DEFAULT ''::text NOT NULL,
    year text DEFAULT ''::text NOT NULL,
    language text DEFAULT ''::text NOT NULL,
    isbn text DEFAULT ''::text NOT NULL,
    file_name text DEFAULT ''::text NOT NULL,
    file_path text DEFAULT ''::text NOT NULL,
    file_size bigint DEFAULT 0 NOT NULL,
    sha256 text DEFAULT ''::text NOT NULL,
    weread_status text DEFAULT 'none'::text NOT NULL,
    weread_book_id text DEFAULT ''::text NOT NULL,
    weread_error text DEFAULT ''::text NOT NULL,
    weread_sent_at timestamp with time zone,
    actor text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    reading_status text DEFAULT ''::text NOT NULL,
    shelf_tags_json text DEFAULT '[]'::text NOT NULL,
    cover_updated_at timestamp with time zone
);


--
-- Name: book_downloads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.book_downloads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: book_downloads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.book_downloads_id_seq OWNED BY public.book_downloads.id;


--
-- Name: book_highlights; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_highlights (
    id bigint NOT NULL,
    book_id bigint NOT NULL,
    cfi text NOT NULL,
    quote text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    chapter_title text DEFAULT ''::text NOT NULL,
    color text DEFAULT 'amber'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: book_highlights_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.book_highlights_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: book_highlights_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.book_highlights_id_seq OWNED BY public.book_highlights.id;


--
-- Name: book_read_coverage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_read_coverage (
    book_id bigint NOT NULL,
    chapter_index integer NOT NULL,
    max_fraction double precision DEFAULT 0 NOT NULL,
    dwell_seconds integer DEFAULT 0 NOT NULL,
    verified_read boolean DEFAULT false NOT NULL,
    first_read_at timestamp with time zone DEFAULT now() NOT NULL,
    last_read_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: book_reading_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_reading_sessions (
    id bigint NOT NULL,
    book_id bigint NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    ended_at timestamp with time zone DEFAULT now() NOT NULL,
    duration_seconds integer DEFAULT 0 NOT NULL,
    start_fraction double precision DEFAULT 0 NOT NULL,
    end_fraction double precision DEFAULT 0 NOT NULL,
    chapter_title text DEFAULT ''::text NOT NULL,
    client text DEFAULT ''::text NOT NULL
);


--
-- Name: book_reading_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.book_reading_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: book_reading_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.book_reading_sessions_id_seq OWNED BY public.book_reading_sessions.id;


--
-- Name: book_reading_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_reading_state (
    book_id bigint NOT NULL,
    cfi text DEFAULT ''::text NOT NULL,
    fraction double precision DEFAULT 0 NOT NULL,
    chapter_title text DEFAULT ''::text NOT NULL,
    last_read_at timestamp with time zone,
    total_seconds integer DEFAULT 0 NOT NULL,
    prefs_json text DEFAULT '{}'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    spoiler_mode text DEFAULT 'protect'::text NOT NULL,
    current_chapter_index integer DEFAULT 0 NOT NULL,
    client_prefs_json text DEFAULT '{}'::text NOT NULL,
    client_updated_at timestamp with time zone
);


--
-- Name: briefs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.briefs (
    id bigint NOT NULL,
    kind text NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    waiting jsonb DEFAULT '[]'::jsonb NOT NULL,
    slug text DEFAULT ''::text NOT NULL,
    seen_at timestamp with time zone,
    CONSTRAINT briefs_kind_check CHECK (((kind = ANY (ARRAY['早报'::text, '晚间整理'::text, '周回顾'::text, '月报'::text, '年度回顾'::text, '自由时间制物'::text, '深研手记'::text, '晨间带回'::text])) OR (kind ~ '^(自由时间制物|深研手记|晨间带回)·[2-9][0-9]*$'::text)))
);


--
-- Name: briefs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.briefs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: briefs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.briefs_id_seq OWNED BY public.briefs.id;


--
-- Name: budgets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.budgets (
    id bigint NOT NULL,
    category text DEFAULT '餐饮'::text NOT NULL,
    owner text DEFAULT '个人'::text NOT NULL,
    currency text DEFAULT 'JPY'::text NOT NULL,
    monthly_limit numeric(14,2) NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT budgets_category_check CHECK ((category = ANY (ARRAY['餐饮'::text, '日用'::text, '交通'::text, '住房'::text, '通讯订阅'::text, '数码'::text, '医疗'::text, '学业科研'::text, '娱乐'::text, '人情'::text, '公司经营'::text, '其他'::text]))),
    CONSTRAINT budgets_currency_check CHECK ((currency = ANY (ARRAY['JPY'::text, 'CNY'::text, 'USD'::text, 'EUR'::text, 'HKD'::text]))),
    CONSTRAINT budgets_monthly_limit_check CHECK ((monthly_limit > (0)::numeric)),
    CONSTRAINT budgets_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text])))
);


--
-- Name: budgets_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.budgets_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: budgets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.budgets_id_seq OWNED BY public.budgets.id;


--
-- Name: butler_chat_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.butler_chat_items (
    run_id bigint NOT NULL,
    item_id bigint NOT NULL
);


--
-- Name: butler_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.butler_items (
    id bigint NOT NULL,
    run_id bigint,
    key text NOT NULL,
    mode text NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    action text DEFAULT ''::text NOT NULL,
    undo text DEFAULT ''::text NOT NULL,
    status text NOT NULL,
    snooze_until date,
    result text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    decided_by text,
    basis bigint,
    targets text[] DEFAULT '{}'::text[] NOT NULL,
    declined text[] DEFAULT '{}'::text[] NOT NULL,
    exec jsonb DEFAULT '{}'::jsonb NOT NULL,
    atype text DEFAULT ''::text NOT NULL,
    reject_reason text DEFAULT ''::text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    reworded integer DEFAULT 0 NOT NULL,
    did text DEFAULT ''::text NOT NULL,
    evidence text DEFAULT ''::text NOT NULL,
    choices text DEFAULT ''::text NOT NULL,
    recommend smallint,
    due date,
    parent_item_id bigint,
    concern_key text DEFAULT ''::text NOT NULL,
    bridge_task_id bigint,
    approval_fingerprint text DEFAULT ''::text NOT NULL,
    high_impact_reason text DEFAULT ''::text NOT NULL,
    user_decision text DEFAULT ''::text NOT NULL,
    CONSTRAINT butler_items_key_check CHECK ((key ~ '^[^[:space:]A-Z]{3,81}$'::text)),
    CONSTRAINT butler_items_mode_check CHECK ((mode = ANY (ARRAY['done'::text, 'suggested'::text]))),
    CONSTRAINT butler_items_status_check CHECK ((status = ANY (ARRAY['done'::text, 'undone'::text, 'open'::text, 'accepted'::text, 'partial'::text, 'running'::text, 'rejected'::text, 'later'::text, 'failed'::text, 'expired'::text, 'unclear'::text, 'dismissed'::text])))
);


--
-- Name: butler_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.butler_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: butler_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.butler_items_id_seq OWNED BY public.butler_items.id;


--
-- Name: butler_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.butler_notes (
    key text NOT NULL,
    body text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    by_user boolean DEFAULT false NOT NULL,
    nenrin_fact bigint,
    nenrin_version integer,
    revision bigint DEFAULT 1 NOT NULL,
    write_token uuid DEFAULT gen_random_uuid() NOT NULL,
    CONSTRAINT butler_notes_key_check CHECK ((key ~ '^[^[:space:]A-Z]{3,61}$'::text))
);


--
-- Name: butler_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.butler_runs (
    id bigint NOT NULL,
    job text NOT NULL,
    trigger text NOT NULL,
    input text DEFAULT ''::text NOT NULL,
    thread_id bigint,
    model text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    steps integer DEFAULT 0 NOT NULL,
    tokens_in integer DEFAULT 0 NOT NULL,
    tokens_out integer DEFAULT 0 NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    transcript text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    cancel_requested boolean DEFAULT false NOT NULL,
    request_context text DEFAULT ''::text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    pending_steer text DEFAULT ''::text NOT NULL,
    persona_id text DEFAULT 'nijika'::text NOT NULL,
    origin_thread_id bigint,
    origin_message_id bigint,
    CONSTRAINT butler_runs_status_check CHECK ((status = ANY (ARRAY['running'::text, 'done'::text, 'failed'::text, 'cancelled'::text])))
);


--
-- Name: butler_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.butler_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: butler_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.butler_runs_id_seq OWNED BY public.butler_runs.id;


--
-- Name: butler_schedule; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.butler_schedule (
    job text NOT NULL,
    last_slot text NOT NULL,
    last_run timestamp with time zone DEFAULT now() NOT NULL,
    try_slot text DEFAULT ''::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_try timestamp with time zone
);


--
-- Name: calendar_events_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.calendar_events_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: calendar_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_events (
    id text NOT NULL,
    account text NOT NULL,
    calendar_id text NOT NULL,
    event_id text NOT NULL,
    status text DEFAULT 'confirmed'::text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    location text DEFAULT ''::text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    attendees text DEFAULT ''::text NOT NULL,
    organizer_self boolean DEFAULT true NOT NULL,
    start_at timestamp with time zone,
    end_at timestamp with time zone,
    all_day boolean DEFAULT false NOT NULL,
    html_link text DEFAULT ''::text NOT NULL,
    remote_updated timestamp with time zone,
    reminded_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    uid text DEFAULT ''::text NOT NULL,
    etag text DEFAULT ''::text NOT NULL,
    sync_state text DEFAULT 'synced'::text NOT NULL,
    source_kind text DEFAULT 'gcal'::text NOT NULL,
    raw_ics text DEFAULT ''::text NOT NULL,
    seq bigint DEFAULT nextval('public.calendar_events_seq'::regclass) NOT NULL,
    series_id text DEFAULT ''::text NOT NULL,
    series_rule text DEFAULT ''::text NOT NULL,
    gcal_recurring_event_id text DEFAULT ''::text NOT NULL,
    gcal_original_start text DEFAULT ''::text NOT NULL,
    gcal_has_recurrence boolean DEFAULT false NOT NULL
);


--
-- Name: calendar_gcal_instances; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_gcal_instances (
    account text NOT NULL,
    calendar_id text NOT NULL,
    event_id text NOT NULL,
    master_event_id text NOT NULL,
    ical_uid text DEFAULT ''::text NOT NULL,
    etag text DEFAULT ''::text NOT NULL,
    sequence integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'confirmed'::text NOT NULL,
    orig_start_kind text DEFAULT ''::text NOT NULL,
    orig_start_value text DEFAULT ''::text NOT NULL,
    orig_start_tz text DEFAULT ''::text NOT NULL,
    orig_start_raw jsonb DEFAULT '{}'::jsonb NOT NULL,
    remote_resource text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: calendar_gcal_master_sync; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_gcal_master_sync (
    account text NOT NULL,
    calendar_id text NOT NULL,
    sync_token text DEFAULT ''::text NOT NULL,
    last_sync timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    series_seen integer DEFAULT 0 NOT NULL,
    instances_seen integer DEFAULT 0 NOT NULL
);


--
-- Name: calendar_gcal_reconcile; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_gcal_reconcile (
    account text NOT NULL,
    calendar_id text NOT NULL,
    master_event_id text NOT NULL,
    status text NOT NULL,
    window_from timestamp with time zone NOT NULL,
    window_until timestamp with time zone NOT NULL,
    expected_count integer DEFAULT 0 NOT NULL,
    actual_count integer DEFAULT 0 NOT NULL,
    diff_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: calendar_gcal_series; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_gcal_series (
    account text NOT NULL,
    calendar_id text NOT NULL,
    master_event_id text NOT NULL,
    ical_uid text DEFAULT ''::text NOT NULL,
    etag text DEFAULT ''::text NOT NULL,
    sequence integer DEFAULT 0 NOT NULL,
    status text DEFAULT 'confirmed'::text NOT NULL,
    recurrence_lines jsonb DEFAULT '[]'::jsonb NOT NULL,
    start_tz text DEFAULT ''::text NOT NULL,
    remote_resource text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: calendar_sync; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.calendar_sync (
    account text NOT NULL,
    calendar_id text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    sync_token text DEFAULT ''::text NOT NULL,
    last_sync timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    events_seen integer DEFAULT 0 NOT NULL,
    covered_from timestamp with time zone,
    covered_until timestamp with time zone
);


--
-- Name: charges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.charges (
    id bigint NOT NULL,
    message_id text,
    account text NOT NULL,
    merchant text NOT NULL,
    product text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    amount numeric,
    currency text DEFAULT ''::text NOT NULL,
    period text DEFAULT 'none'::text NOT NULL,
    charged_on date,
    next_renewal date,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    order_ref text DEFAULT ''::text NOT NULL,
    voided_by text DEFAULT ''::text NOT NULL,
    auth_stage text DEFAULT 'final'::text NOT NULL,
    category text DEFAULT ''::text NOT NULL,
    book text DEFAULT ''::text NOT NULL,
    subscription_id bigint,
    CONSTRAINT charges_auth_stage_check CHECK ((auth_stage = ANY (ARRAY['final'::text, 'preauth'::text]))),
    CONSTRAINT charges_kind_check CHECK ((kind = ANY (ARRAY['subscription'::text, 'one_time'::text, 'refund'::text, 'trial'::text, 'renewal_notice'::text]))),
    CONSTRAINT charges_period_check CHECK ((period = ANY (ARRAY['week'::text, 'month'::text, 'year'::text, 'none'::text])))
);


--
-- Name: charges_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.charges_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: charges_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.charges_id_seq OWNED BY public.charges.id;


--
-- Name: chat_attachments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_attachments (
    id uuid NOT NULL,
    actor text NOT NULL,
    name text NOT NULL,
    extracted text NOT NULL,
    method text NOT NULL,
    chars integer NOT NULL,
    tokens integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    images_sealed text DEFAULT ''::text NOT NULL
);


--
-- Name: chat_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_files (
    id text NOT NULL,
    name text NOT NULL,
    mime text NOT NULL,
    size integer NOT NULL,
    data bytea,
    text text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    blob_key text,
    origin text,
    sha256 text,
    uploaded_by text
);


--
-- Name: chat_message_marks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_message_marks (
    message_id bigint NOT NULL,
    verdict text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    handled_at timestamp with time zone,
    handled_note text DEFAULT ''::text NOT NULL,
    pattern text DEFAULT ''::text NOT NULL,
    better_reply text DEFAULT ''::text NOT NULL,
    CONSTRAINT chat_message_marks_verdict_check CHECK ((verdict = ANY (ARRAY['got'::text, 'missed'::text, 'dont'::text])))
);


--
-- Name: chat_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_messages (
    id bigint NOT NULL,
    thread_id bigint NOT NULL,
    parent_id bigint,
    role text NOT NULL,
    speaker text DEFAULT 'model'::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    parts text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'done'::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    tokens_in integer DEFAULT 0 NOT NULL,
    tokens_out integer DEFAULT 0 NOT NULL,
    run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    focus text DEFAULT ''::text NOT NULL,
    author text DEFAULT ''::text NOT NULL,
    client_nonce text,
    CONSTRAINT chat_messages_role_check CHECK ((role = ANY (ARRAY['user'::text, 'assistant'::text]))),
    CONSTRAINT chat_messages_speaker_check CHECK (((speaker = ANY (ARRAY['user'::text, 'model'::text, 'nijika'::text])) OR (speaker ~ '^card_[a-f0-9]{24}$'::text))),
    CONSTRAINT chat_messages_status_check CHECK ((status = ANY (ARRAY['streaming'::text, 'done'::text, 'failed'::text, 'stopped'::text])))
);


--
-- Name: chat_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.chat_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_messages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chat_messages_id_seq OWNED BY public.chat_messages.id;


--
-- Name: chat_secret_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_secret_deliveries (
    id text NOT NULL,
    name text NOT NULL,
    label text DEFAULT ''::text NOT NULL,
    value_sealed text NOT NULL,
    run_id bigint,
    created_by text DEFAULT 'owner'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    consumed_at timestamp with time zone
);


--
-- Name: chat_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_threads (
    id bigint NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    legacy_root bigint,
    unread_at timestamp with time zone,
    pin_key text,
    created_by text DEFAULT ''::text NOT NULL,
    thread_kind text DEFAULT 'chat'::text NOT NULL,
    parent_thread_id bigint,
    parent_message_id bigint,
    task_status text DEFAULT ''::text NOT NULL,
    task_specialist text DEFAULT ''::text NOT NULL,
    task_goal text DEFAULT ''::text NOT NULL,
    task_summary text DEFAULT ''::text NOT NULL,
    task_deliverables text DEFAULT ''::text NOT NULL,
    task_progress_label text DEFAULT ''::text NOT NULL,
    task_active_message_id bigint,
    task_generation integer DEFAULT 0 NOT NULL,
    task_started_at timestamp with time zone,
    task_finished_at timestamp with time zone,
    task_domain text DEFAULT 'general'::text NOT NULL,
    task_plan_steps text DEFAULT ''::text NOT NULL,
    task_steps_revision integer DEFAULT 0 NOT NULL,
    task_workshop_id text DEFAULT ''::text NOT NULL,
    task_source text DEFAULT 'user'::text NOT NULL,
    task_execution_identity text DEFAULT 'owner_task'::text NOT NULL,
    task_event_trigger_id bigint,
    task_stop_requested_at timestamp with time zone,
    task_chat_outcome text DEFAULT ''::text NOT NULL,
    task_resume_pending boolean DEFAULT false NOT NULL,
    task_resume_requested_at timestamp with time zone,
    task_resume_attempts integer DEFAULT 0 NOT NULL,
    task_resume_decision text DEFAULT ''::text NOT NULL,
    task_resume_item_title text DEFAULT ''::text NOT NULL,
    task_origin_user_message_id bigint,
    task_origin_run_id bigint,
    task_resume_pending_id bigint,
    CONSTRAINT chk_chat_threads_task_status CHECK ((task_status = ANY (ARRAY[''::text, 'running'::text, 'waiting_user'::text, 'done'::text, 'failed'::text, 'stopped'::text]))),
    CONSTRAINT chk_chat_threads_thread_kind CHECK ((thread_kind = ANY (ARRAY['main'::text, 'chat'::text, 'task'::text])))
);


--
-- Name: chat_threads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.chat_threads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: chat_threads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.chat_threads_id_seq OWNED BY public.chat_threads.id;


--
-- Name: cinema_continue_hidden; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cinema_continue_hidden (
    owner text NOT NULL,
    item_id text NOT NULL,
    hidden_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: cinema_media_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cinema_media_jobs (
    id bigint NOT NULL,
    owner text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    pick integer DEFAULT 1 NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    status text NOT NULL,
    message text DEFAULT ''::text NOT NULL,
    tmdb_id integer,
    path text DEFAULT ''::text NOT NULL,
    day date NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    target_kind text,
    season_no integer,
    episode_count integer,
    check_after timestamp with time zone,
    CONSTRAINT cinema_media_jobs_status_check CHECK ((status = ANY (ARRAY['submitted'::text, 'offline'::text, 'in_library'::text, 'failed'::text, 'duplicate'::text, 'queued'::text, 'searching'::text, 'waiting'::text, 'checking'::text, 'cancelled'::text]))),
    CONSTRAINT cinema_media_jobs_target_kind_check CHECK ((target_kind = ANY (ARRAY['movie'::text, 'tv'::text])))
);


--
-- Name: cinema_media_jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cinema_media_jobs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cinema_media_jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cinema_media_jobs_id_seq OWNED BY public.cinema_media_jobs.id;


--
-- Name: cinema_subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cinema_subscriptions (
    id bigint NOT NULL,
    owner text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    season integer,
    tmdb_id integer,
    media_source text DEFAULT 'themoviedb'::text NOT NULL,
    media_id text DEFAULT ''::text NOT NULL,
    subscribe_id bigint,
    status text NOT NULL,
    message text DEFAULT ''::text NOT NULL,
    strm_files integer DEFAULT 0 NOT NULL,
    day date NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cinema_subscriptions_status_check CHECK ((status = ANY (ARRAY['subscribed'::text, 'already'::text, 'in_library'::text, 'failed'::text])))
);


--
-- Name: cinema_subscriptions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cinema_subscriptions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cinema_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cinema_subscriptions_id_seq OWNED BY public.cinema_subscriptions.id;


--
-- Name: cinema_watches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cinema_watches (
    id bigint NOT NULL,
    owner text NOT NULL,
    watch_id text NOT NULL,
    item_id text NOT NULL,
    series_id text DEFAULT ''::text NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    episode_label text DEFAULT ''::text NOT NULL,
    year integer,
    duration real DEFAULT 0 NOT NULL,
    watched real DEFAULT 0 NOT NULL,
    "position" real DEFAULT 0 NOT NULL,
    finished boolean DEFAULT false NOT NULL,
    player text DEFAULT 'browser'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cinema_watches_player_check CHECK ((player = ANY (ARRAY['browser'::text, 'iina'::text, 'infuse'::text])))
);


--
-- Name: cinema_watches_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cinema_watches_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cinema_watches_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cinema_watches_id_seq OWNED BY public.cinema_watches.id;


--
-- Name: cluster_epoch; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cluster_epoch (
    id smallint DEFAULT 1 NOT NULL,
    epoch bigint DEFAULT 1 NOT NULL,
    owner_node text DEFAULT 'oci'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT cluster_epoch_id_check CHECK ((id = 1))
);


--
-- Name: cognitive_concepts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognitive_concepts (
    id bigint NOT NULL,
    concept_key text NOT NULL,
    canonical_label text NOT NULL,
    aliases_json text DEFAULT '{}'::text NOT NULL,
    domain text DEFAULT ''::text NOT NULL,
    heard boolean DEFAULT false NOT NULL,
    knows_term boolean DEFAULT false NOT NULL,
    understands_core boolean DEFAULT false NOT NULL,
    can_exemplify boolean DEFAULT false NOT NULL,
    can_apply boolean DEFAULT false NOT NULL,
    can_distinguish boolean DEFAULT false NOT NULL,
    can_critique boolean DEFAULT false NOT NULL,
    has_misconception boolean DEFAULT false NOT NULL,
    misconception_note text DEFAULT ''::text NOT NULL,
    confidence double precision DEFAULT 0.5 NOT NULL,
    user_locked boolean DEFAULT false NOT NULL,
    evidence_json text DEFAULT '[]'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: cognitive_concepts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cognitive_concepts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cognitive_concepts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cognitive_concepts_id_seq OWNED BY public.cognitive_concepts.id;


--
-- Name: cognitive_grammar_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognitive_grammar_items (
    id bigint NOT NULL,
    lang text NOT NULL,
    pattern_key text NOT NULL,
    label text NOT NULL,
    state text DEFAULT 'unknown'::text NOT NULL,
    misread_risk text DEFAULT 'low'::text NOT NULL,
    confidence double precision DEFAULT 0.5 NOT NULL,
    user_locked boolean DEFAULT false NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    evidence_json text DEFAULT '[]'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: cognitive_grammar_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cognitive_grammar_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cognitive_grammar_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cognitive_grammar_items_id_seq OWNED BY public.cognitive_grammar_items.id;


--
-- Name: cognitive_lexicon_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognitive_lexicon_items (
    id bigint NOT NULL,
    lang text NOT NULL,
    lemma text NOT NULL,
    reading text DEFAULT ''::text NOT NULL,
    sense_key text DEFAULT ''::text NOT NULL,
    pos text DEFAULT ''::text NOT NULL,
    meaning_state text DEFAULT 'unknown'::text NOT NULL,
    reading_state text DEFAULT 'unknown'::text NOT NULL,
    confidence double precision DEFAULT 0.5 NOT NULL,
    evidence_strength text DEFAULT 'weak'::text NOT NULL,
    needs_verification boolean DEFAULT false NOT NULL,
    user_locked boolean DEFAULT false NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    evidence_json text DEFAULT '[]'::text NOT NULL,
    seen_count integer DEFAULT 1 NOT NULL,
    last_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: cognitive_lexicon_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cognitive_lexicon_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cognitive_lexicon_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cognitive_lexicon_items_id_seq OWNED BY public.cognitive_lexicon_items.id;


--
-- Name: cognitive_observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cognitive_observations (
    id bigint NOT NULL,
    signal_kind text NOT NULL,
    strength text NOT NULL,
    lang text DEFAULT ''::text NOT NULL,
    target_kind text NOT NULL,
    target_key text NOT NULL,
    book_id bigint,
    chapter_index integer,
    payload_sealed text DEFAULT ''::text NOT NULL,
    idempotency_key text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: cognitive_observations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.cognitive_observations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: cognitive_observations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.cognitive_observations_id_seq OWNED BY public.cognitive_observations.id;


--
-- Name: collab_letters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.collab_letters (
    id bigint NOT NULL,
    public_id text NOT NULL,
    collaborator text NOT NULL,
    body text NOT NULL,
    origin_ref text NOT NULL,
    origin_task_id bigint,
    from_untrusted boolean NOT NULL,
    hold_main boolean NOT NULL,
    state text NOT NULL,
    reply text DEFAULT ''::text NOT NULL,
    taken_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT collab_letters_state_check CHECK ((state = ANY (ARRAY['waiting'::text, 'taken'::text, 'returned'::text, 'cancelled'::text])))
);


--
-- Name: collab_letters_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.collab_letters_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: collab_letters_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.collab_letters_id_seq OWNED BY public.collab_letters.id;


--
-- Name: concerns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.concerns (
    id bigint NOT NULL,
    key text NOT NULL,
    origin text NOT NULL,
    title text NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    view text DEFAULT ''::text NOT NULL,
    confidence text DEFAULT ''::text NOT NULL,
    question text DEFAULT ''::text NOT NULL,
    log text DEFAULT ''::text NOT NULL,
    to_say text DEFAULT ''::text NOT NULL,
    weight real DEFAULT 1 NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    waiting_for text DEFAULT ''::text NOT NULL,
    next_look timestamp with time zone,
    user_mark text DEFAULT ''::text NOT NULL,
    correction text DEFAULT ''::text NOT NULL,
    thoughts integer DEFAULT 0 NOT NULL,
    last_thought_at timestamp with time zone,
    source_seen_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    tell_thread bigint,
    watch_kind text DEFAULT ''::text NOT NULL,
    watch_anchor text DEFAULT ''::text NOT NULL,
    CONSTRAINT concerns_confidence_check CHECK ((confidence = ANY (ARRAY[''::text, 'low'::text, 'mid'::text, 'high'::text]))),
    CONSTRAINT concerns_origin_check CHECK ((origin = ANY (ARRAY['portrait'::text, 'next'::text, 'tension'::text, 'item'::text, 'inventory'::text, 'user'::text, 'self'::text, 'life'::text, 'mail'::text]))),
    CONSTRAINT concerns_status_check CHECK ((status = ANY (ARRAY['open'::text, 'waiting'::text, 'dropped'::text, 'closed'::text, 'paused'::text]))),
    CONSTRAINT concerns_user_mark_check CHECK ((user_mark = ANY (ARRAY[''::text, 'pin'::text, 'mute'::text]))),
    CONSTRAINT concerns_watch_kind_check CHECK ((watch_kind = ANY (ARRAY[''::text, 'reply'::text, 'refund'::text, 'delivery'::text])))
);


--
-- Name: concerns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.concerns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: concerns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.concerns_id_seq OWNED BY public.concerns.id;


--
-- Name: conclusions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.conclusions (
    id bigint NOT NULL,
    domain text DEFAULT '经历'::text NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    title text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'butler'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    CONSTRAINT conclusions_domain_check CHECK ((domain = ANY (ARRAY['目标'::text, '人'::text, '经历'::text, '健康'::text, '钱'::text, '综合'::text]))),
    CONSTRAINT conclusions_title_check CHECK (((char_length(title) >= 1) AND (char_length(title) <= 160)))
);


--
-- Name: conclusions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.conclusions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: conclusions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.conclusions_id_seq OWNED BY public.conclusions.id;


--
-- Name: daily_reviews; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.daily_reviews (
    on_date date NOT NULL,
    spectrum_sealed text DEFAULT ''::text NOT NULL,
    mentor_critique text DEFAULT ''::text NOT NULL,
    applied_items jsonb DEFAULT '{}'::jsonb NOT NULL,
    action_item_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    techo_sealed text DEFAULT ''::text NOT NULL,
    techo_updated_at timestamp with time zone
);


--
-- Name: day_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.day_pages (
    on_date date NOT NULL,
    version integer NOT NULL,
    payload text NOT NULL,
    digest text NOT NULL,
    counts jsonb DEFAULT '{}'::jsonb NOT NULL,
    frozen_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: day_recordings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.day_recordings (
    id bigint NOT NULL,
    client_id text NOT NULL,
    device text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone NOT NULL,
    on_date date NOT NULL,
    lang text DEFAULT ''::text NOT NULL,
    transcript text DEFAULT ''::text NOT NULL,
    flagged boolean DEFAULT false NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    digested_at timestamp with time zone,
    CONSTRAINT day_recordings_check CHECK ((ended_at >= started_at))
);


--
-- Name: day_recordings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.day_recordings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: day_recordings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.day_recordings_id_seq OWNED BY public.day_recordings.id;


--
-- Name: desk_card_marks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.desk_card_marks (
    id bigint NOT NULL,
    desk_version integer NOT NULL,
    desk_stamp timestamp with time zone DEFAULT '1970-01-01 09:00:00+09'::timestamp with time zone NOT NULL,
    card_id text NOT NULL,
    title_sealed text DEFAULT ''::text NOT NULL,
    verdict text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT desk_card_marks_verdict_check CHECK ((verdict = ANY (ARRAY['done'::text, 'hide'::text])))
);


--
-- Name: desk_card_marks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.desk_card_marks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: desk_card_marks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.desk_card_marks_id_seq OWNED BY public.desk_card_marks.id;


--
-- Name: desk_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.desk_state (
    version integer NOT NULL,
    mode text DEFAULT 'morning'::text NOT NULL,
    cartridge_slug text DEFAULT 'sunlit'::text NOT NULL,
    manifest_sealed text NOT NULL,
    reason_note text DEFAULT ''::text NOT NULL,
    actor text DEFAULT 'system'::text NOT NULL,
    is_current boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: dev_deliverables; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dev_deliverables (
    id bigint NOT NULL,
    event_id text NOT NULL,
    item_id bigint,
    project text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    branch text DEFAULT ''::text NOT NULL,
    base_sha text DEFAULT ''::text NOT NULL,
    head_sha text DEFAULT ''::text NOT NULL,
    files_changed jsonb DEFAULT '[]'::jsonb NOT NULL,
    diff_stat text DEFAULT ''::text NOT NULL,
    test_passed integer DEFAULT 0 NOT NULL,
    test_skipped integer DEFAULT 0 NOT NULL,
    test_failed integer DEFAULT 0 NOT NULL,
    reviewer_hand text DEFAULT ''::text NOT NULL,
    review_verdict text DEFAULT ''::text NOT NULL,
    review_note text DEFAULT ''::text NOT NULL,
    touches_ui boolean DEFAULT false NOT NULL,
    is_sensitive boolean DEFAULT false NOT NULL,
    sensitivity_reason text DEFAULT ''::text NOT NULL,
    screenshots jsonb DEFAULT '[]'::jsonb NOT NULL,
    state text DEFAULT 'ready'::text NOT NULL,
    deployed_sha text DEFAULT ''::text NOT NULL,
    pre_deploy_sha text DEFAULT ''::text NOT NULL,
    raw_evidence jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    coder_hand text DEFAULT 'codex'::text NOT NULL,
    diff_excerpt_sealed text,
    change_notes jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: dev_deliverables_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.dev_deliverables_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: dev_deliverables_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.dev_deliverables_id_seq OWNED BY public.dev_deliverables.id;


--
-- Name: devices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.devices (
    id bigint NOT NULL,
    name text NOT NULL,
    kind text DEFAULT '电脑'::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    bought_on date,
    price numeric(14,2),
    currency text DEFAULT 'JPY'::text NOT NULL,
    warranty_until date,
    status text DEFAULT '在用'::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT devices_currency_check CHECK ((currency = ANY (ARRAY['JPY'::text, 'CNY'::text, 'USD'::text, 'EUR'::text, 'HKD'::text]))),
    CONSTRAINT devices_kind_check CHECK ((kind = ANY (ARRAY['电脑'::text, '手机平板'::text, '服务器'::text, '外设显示'::text, '网络存储'::text, '其他'::text]))),
    CONSTRAINT devices_status_check CHECK ((status = ANY (ARRAY['在用'::text, '备用'::text, '闲置'::text, '已出'::text, '报废'::text])))
);


--
-- Name: devices_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.devices_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: devices_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.devices_id_seq OWNED BY public.devices.id;


--
-- Name: document_recognition_attempts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_recognition_attempts (
    id bigint NOT NULL,
    actor text NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    tokens bigint DEFAULT 0 NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone
);


--
-- Name: document_recognition_attempts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.document_recognition_attempts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: document_recognition_attempts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.document_recognition_attempts_id_seq OWNED BY public.document_recognition_attempts.id;


--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id bigint NOT NULL,
    title text NOT NULL,
    kind text DEFAULT '合同'::text NOT NULL,
    owner text DEFAULT '个人'::text NOT NULL,
    issued_on date,
    expires_on date,
    location text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT documents_kind_check CHECK ((kind = ANY (ARRAY['证件'::text, '合同'::text, '税务法人'::text, '保险'::text, '发票保修'::text, '其他'::text]))),
    CONSTRAINT documents_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text])))
);


--
-- Name: documents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.documents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: documents_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.documents_id_seq OWNED BY public.documents.id;


--
-- Name: dossiers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dossiers (
    id bigint NOT NULL,
    slug text NOT NULL,
    title text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    priority integer DEFAULT 50 NOT NULL,
    due_date date,
    project text DEFAULT ''::text NOT NULL,
    narrative_sealed text DEFAULT ''::text NOT NULL,
    half_step_sealed text DEFAULT ''::text NOT NULL,
    next_label text DEFAULT '交给我拍板'::text NOT NULL,
    action_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    evidence_refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    snoozed_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT dossiers_status_check CHECK ((status = ANY (ARRAY['active'::text, 'waiting'::text, 'snoozed'::text, 'resolved'::text, 'archived'::text])))
);


--
-- Name: dossiers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.dossiers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: dossiers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.dossiers_id_seq OWNED BY public.dossiers.id;


--
-- Name: energy_anchors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.energy_anchors (
    id bigint NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    local_day date NOT NULL,
    source text DEFAULT 'watch'::text NOT NULL,
    note_sealed text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: energy_anchors_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.energy_anchors_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: energy_anchors_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.energy_anchors_id_seq OWNED BY public.energy_anchors.id;


--
-- Name: escrow_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.escrow_orders (
    id bigint NOT NULL,
    source text DEFAULT 'mercari_system'::text NOT NULL,
    ext_id text NOT NULL,
    marketplace text DEFAULT ''::text NOT NULL,
    item_id text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    ordered_on date DEFAULT CURRENT_DATE NOT NULL,
    gross_amount numeric(14,2) NOT NULL,
    est_net_amount numeric(14,2),
    currency text DEFAULT 'JPY'::text NOT NULL,
    owner text DEFAULT '公司'::text NOT NULL,
    stage text DEFAULT 'awaiting_settlement'::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT escrow_orders_gross_amount_check CHECK ((gross_amount >= (0)::numeric)),
    CONSTRAINT escrow_orders_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text]))),
    CONSTRAINT escrow_orders_stage_check CHECK ((stage = ANY (ARRAY['awaiting_payment'::text, 'awaiting_shipment'::text, 'awaiting_settlement'::text, 'settled'::text, 'cancelled'::text])))
);


--
-- Name: escrow_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.escrow_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: escrow_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.escrow_orders_id_seq OWNED BY public.escrow_orders.id;


--
-- Name: event_people; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.event_people (
    event_id bigint NOT NULL,
    person_id bigint NOT NULL
);


--
-- Name: events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.events (
    id bigint NOT NULL,
    source text NOT NULL,
    kind text NOT NULL,
    external_id text,
    hash text NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    actor text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    payload text NOT NULL,
    urgency text DEFAULT 'normal'::text NOT NULL,
    status text DEFAULT 'new'::text NOT NULL,
    routed_to text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    routed_at timestamp with time zone,
    CONSTRAINT events_status_check CHECK ((status = ANY (ARRAY['new'::text, 'routed'::text, 'inbox'::text, 'done'::text, 'ignored'::text, 'failed'::text]))),
    CONSTRAINT events_urgency_check CHECK ((urgency = ANY (ARRAY['urgent'::text, 'normal'::text, 'quiet'::text])))
);


--
-- Name: events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.events_id_seq OWNED BY public.events.id;


--
-- Name: excerpts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.excerpts (
    id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    text text NOT NULL,
    source_ref text DEFAULT ''::text NOT NULL,
    comment text DEFAULT ''::text NOT NULL,
    tags text DEFAULT ''::text NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT excerpts_text_check CHECK (((char_length(text) >= 1) AND (char_length(text) <= 4000)))
);


--
-- Name: excerpts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.excerpts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: excerpts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.excerpts_id_seq OWNED BY public.excerpts.id;


--
-- Name: fanear_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fanear_deliveries (
    id bigint NOT NULL,
    digest text NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    shape text DEFAULT ''::text NOT NULL,
    bytes integer DEFAULT 0 NOT NULL,
    payload text NOT NULL,
    mapped_at timestamp with time zone
);


--
-- Name: fanear_deliveries_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.fanear_deliveries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: fanear_deliveries_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.fanear_deliveries_id_seq OWNED BY public.fanear_deliveries.id;


--
-- Name: fanear_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fanear_files (
    path text NOT NULL,
    is_dir boolean DEFAULT false NOT NULL,
    content text DEFAULT ''::text NOT NULL,
    bytes integer DEFAULT 0 NOT NULL,
    etag text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    read_at timestamp with time zone
);


--
-- Name: fanear_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.fanear_notes (
    id bigint NOT NULL,
    note_key text NOT NULL,
    delivery_id bigint,
    kind text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    on_date date,
    body text DEFAULT ''::text NOT NULL,
    body_digest text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    digested_at timestamp with time zone
);


--
-- Name: fanear_notes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.fanear_notes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: fanear_notes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.fanear_notes_id_seq OWNED BY public.fanear_notes.id;


--
-- Name: gallery_media; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gallery_media (
    id bigint NOT NULL,
    kind text NOT NULL,
    local_key text DEFAULT ''::text NOT NULL,
    local_src text DEFAULT ''::text NOT NULL,
    cat text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    photos_media_id text DEFAULT ''::text NOT NULL,
    photos_base_url text DEFAULT ''::text NOT NULL,
    base_url_at timestamp with time zone,
    width integer,
    height integer,
    nbytes integer,
    migrated_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: gallery_media_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gallery_media_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: gallery_media_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gallery_media_id_seq OWNED BY public.gallery_media.id;


--
-- Name: gallery_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gallery_sources (
    service text NOT NULL,
    secret text NOT NULL,
    label text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text DEFAULT ''::text NOT NULL
);


--
-- Name: gallery_trash; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gallery_trash (
    kind text NOT NULL,
    local_key text NOT NULL,
    deleted_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_by text DEFAULT ''::text NOT NULL
);


--
-- Name: gdrive_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gdrive_accounts (
    email text NOT NULL,
    refresh_token text NOT NULL,
    scopes text DEFAULT ''::text NOT NULL,
    is_primary boolean DEFAULT false NOT NULL,
    connected_at timestamp with time zone DEFAULT now() NOT NULL,
    connected_by text DEFAULT 'owner'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: gdrive_transfer_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gdrive_transfer_items (
    job_id text NOT NULL,
    seq integer NOT NULL,
    src_id text NOT NULL,
    parent_src_id text NOT NULL,
    item_type text NOT NULL,
    name text NOT NULL,
    target_name text NOT NULL,
    rel_path text NOT NULL,
    dir_path text DEFAULT ''::text NOT NULL,
    mime_type text DEFAULT ''::text NOT NULL,
    src_size bigint DEFAULT 0 NOT NULL,
    src_md5 text DEFAULT ''::text NOT NULL,
    src_sha256 text DEFAULT ''::text NOT NULL,
    src_modified_time text DEFAULT ''::text NOT NULL,
    can_download boolean DEFAULT true NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    dst_id text DEFAULT ''::text NOT NULL,
    dst_parent_id text DEFAULT ''::text NOT NULL,
    dst_size bigint DEFAULT 0 NOT NULL,
    dst_md5 text DEFAULT ''::text NOT NULL,
    dst_sha256 text DEFAULT ''::text NOT NULL,
    upload_url text DEFAULT ''::text NOT NULL,
    uploaded_bytes bigint DEFAULT 0 NOT NULL,
    verified boolean DEFAULT false NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: gdrive_transfer_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gdrive_transfer_jobs (
    job_id text NOT NULL,
    status text DEFAULT 'queued'::text NOT NULL,
    src_email text NOT NULL,
    dst_email text NOT NULL,
    src_folder_id text DEFAULT 'root'::text NOT NULL,
    dest_folder text NOT NULL,
    dest_folder_id text DEFAULT ''::text NOT NULL,
    scan_complete boolean DEFAULT false NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone
);


--
-- Name: goal_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.goal_logs (
    id bigint NOT NULL,
    goal_id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    amount numeric,
    unit text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: goal_logs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.goal_logs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: goal_logs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.goal_logs_id_seq OWNED BY public.goal_logs.id;


--
-- Name: goal_observations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.goal_observations (
    goal_id bigint NOT NULL,
    evaluation_day date NOT NULL,
    rule_version integer DEFAULT 1 NOT NULL,
    evidence_revision integer DEFAULT 1 NOT NULL,
    result_sealed text DEFAULT ''::text NOT NULL,
    source_refs_sealed text DEFAULT ''::text NOT NULL,
    user_override_sealed text DEFAULT ''::text NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: goal_steps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.goal_steps (
    id bigint NOT NULL,
    goal_id bigint NOT NULL,
    title text NOT NULL,
    done boolean DEFAULT false NOT NULL,
    due date,
    ord integer DEFAULT 0 NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    done_at timestamp with time zone,
    created_by text DEFAULT 'owner'::text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT goal_steps_title_check CHECK (((char_length(title) >= 1) AND (char_length(title) <= 200)))
);


--
-- Name: goal_steps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.goal_steps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: goal_steps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.goal_steps_id_seq OWNED BY public.goal_steps.id;


--
-- Name: goals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.goals (
    id bigint NOT NULL,
    title text NOT NULL,
    area text DEFAULT '学习'::text NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    measure text DEFAULT ''::text NOT NULL,
    target_date date,
    status text DEFAULT '进行中'::text NOT NULL,
    progress integer DEFAULT 0 NOT NULL,
    nenrin_fact bigint,
    nenrin_version integer,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    sync_state text DEFAULT 'ok'::text NOT NULL,
    sync_error text DEFAULT ''::text NOT NULL,
    sync_tries integer DEFAULT 0 NOT NULL,
    sync_by text DEFAULT 'agent'::text NOT NULL,
    sync_revision bigint DEFAULT 0 NOT NULL,
    pause_context text DEFAULT ''::text NOT NULL,
    excluded_event_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    measure_spec_sealed text DEFAULT ''::text NOT NULL,
    CONSTRAINT goals_progress_check CHECK (((progress >= 0) AND (progress <= 100))),
    CONSTRAINT goals_status_check CHECK ((status = ANY (ARRAY['进行中'::text, '暂停'::text, '完成'::text, '放弃'::text]))),
    CONSTRAINT goals_sync_by_check CHECK ((sync_by = ANY (ARRAY['owner'::text, 'agent'::text]))),
    CONSTRAINT goals_sync_state_check CHECK ((sync_state = ANY (ARRAY['ok'::text, 'pending'::text, 'failed'::text]))),
    CONSTRAINT goals_title_check CHECK (((char_length(title) >= 1) AND (char_length(title) <= 120)))
);


--
-- Name: goals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.goals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: goals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.goals_id_seq OWNED BY public.goals.id;


--
-- Name: gps_points; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.gps_points (
    id bigint NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    source text DEFAULT 'overland'::text NOT NULL,
    device_id text DEFAULT ''::text NOT NULL,
    payload_sealed text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: gps_points_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.gps_points_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: gps_points_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.gps_points_id_seq OWNED BY public.gps_points.id;


--
-- Name: growth_pairs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_pairs (
    id bigint NOT NULL,
    message_id bigint,
    said text DEFAULT ''::text NOT NULL,
    original text NOT NULL,
    alternative text NOT NULL,
    flip boolean DEFAULT false NOT NULL,
    pick text DEFAULT ''::text NOT NULL,
    picked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT growth_pairs_pick_check CHECK ((pick = ANY (ARRAY[''::text, 'original'::text, 'alternative'::text, 'neither'::text])))
);


--
-- Name: growth_pairs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_pairs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: growth_pairs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_pairs_id_seq OWNED BY public.growth_pairs.id;


--
-- Name: growth_proposals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_proposals (
    id bigint NOT NULL,
    title text NOT NULL,
    rule text NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL,
    score_before real,
    score_after real,
    tested_n integer DEFAULT 0 NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    CONSTRAINT growth_proposals_status_check CHECK ((status = ANY (ARRAY['proposed'::text, 'testing'::text, 'adopted'::text, 'rejected'::text])))
);


--
-- Name: growth_proposals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.growth_proposals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: growth_proposals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.growth_proposals_id_seq OWNED BY public.growth_proposals.id;


--
-- Name: hand_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hand_reports (
    id bigint NOT NULL,
    item_id bigint NOT NULL,
    hand text NOT NULL,
    mode text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: hand_reports_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.hand_reports_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: hand_reports_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.hand_reports_id_seq OWNED BY public.hand_reports.id;


--
-- Name: hand_run_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hand_run_events (
    id bigint NOT NULL,
    item_id bigint,
    event_id text DEFAULT ''::text NOT NULL,
    deliverable_id bigint,
    step text NOT NULL,
    status text DEFAULT 'running'::text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: hand_run_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.hand_run_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: hand_run_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.hand_run_events_id_seq OWNED BY public.hand_run_events.id;


--
-- Name: hands; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hands (
    id text NOT NULL,
    name text NOT NULL,
    kind text NOT NULL,
    host text DEFAULT ''::text NOT NULL,
    good_at text DEFAULT ''::text NOT NULL,
    modes jsonb DEFAULT '[]'::jsonb NOT NULL,
    quota text DEFAULT ''::text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT hands_id_check CHECK ((id ~ '^[a-z0-9][a-z0-9-]{1,40}$'::text)),
    CONSTRAINT hands_kind_check CHECK ((kind = ANY (ARRAY['agent'::text, 'compute'::text, 'device'::text, 'service'::text])))
);


--
-- Name: health_metrics; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_metrics (
    id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    kind text NOT NULL,
    value numeric NOT NULL,
    unit text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: health_metrics_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.health_metrics_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: health_metrics_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.health_metrics_id_seq OWNED BY public.health_metrics.id;


--
-- Name: health_records; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_records (
    id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    kind text DEFAULT '体检'::text NOT NULL,
    title text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    next_due date,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT health_records_kind_check CHECK ((kind = ANY (ARRAY['体检'::text, '就医'::text, '用药'::text, '疫苗'::text, '其他'::text])))
);


--
-- Name: health_records_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.health_records_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: health_records_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.health_records_id_seq OWNED BY public.health_records.id;


--
-- Name: health_samples; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_samples (
    id bigint NOT NULL,
    source text NOT NULL,
    sample_id text NOT NULL,
    kind text NOT NULL,
    on_date date NOT NULL,
    measured_at timestamp with time zone,
    value numeric NOT NULL,
    unit text DEFAULT ''::text NOT NULL,
    mode text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT health_samples_mode_check CHECK ((mode = ANY (ARRAY['delta'::text, 'total'::text, 'point'::text])))
);


--
-- Name: health_samples_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.health_samples_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: health_samples_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.health_samples_id_seq OWNED BY public.health_samples.id;


--
-- Name: health_tombstones; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_tombstones (
    sample_id text NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    on_date date,
    deleted_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: heart_beats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.heart_beats (
    id bigint NOT NULL,
    kind text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    run_id bigint,
    concern_id bigint,
    outcome text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    next_minutes integer,
    CONSTRAINT heart_beats_kind_check CHECK ((kind = ANY (ARRAY['glance'::text, 'think'::text])))
);


--
-- Name: heart_beats_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.heart_beats_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: heart_beats_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.heart_beats_id_seq OWNED BY public.heart_beats.id;


--
-- Name: heart_senses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.heart_senses (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    source text NOT NULL,
    kind text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    salience real NOT NULL,
    seen boolean DEFAULT false NOT NULL
);


--
-- Name: heart_senses_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.heart_senses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: heart_senses_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.heart_senses_id_seq OWNED BY public.heart_senses.id;


--
-- Name: her_reach_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.her_reach_log (
    id bigint NOT NULL,
    message_id bigint,
    held text DEFAULT ''::text NOT NULL,
    tell_class text DEFAULT ''::text NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    delivery_key text DEFAULT ''::text NOT NULL,
    subject_key text DEFAULT ''::text NOT NULL,
    state_hash text DEFAULT ''::text NOT NULL,
    CONSTRAINT her_reach_log_held_check CHECK ((held = ANY (ARRAY[''::text, 'ops'::text, 'quiet'::text, 'repeat'::text, 'no_change'::text])))
);


--
-- Name: her_reach_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.her_reach_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: her_reach_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.her_reach_log_id_seq OWNED BY public.her_reach_log.id;


--
-- Name: interactions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.interactions (
    id bigint NOT NULL,
    person_id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    kind text DEFAULT '聊天'::text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: interactions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.interactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: interactions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.interactions_id_seq OWNED BY public.interactions.id;


--
-- Name: inventory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inventory (
    id bigint NOT NULL,
    source text NOT NULL,
    kind text NOT NULL,
    key text NOT NULL,
    name text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    first_seen timestamp with time zone DEFAULT now() NOT NULL,
    last_seen timestamp with time zone NOT NULL,
    gone_at timestamp with time zone,
    missing_since timestamp with time zone,
    miss_count integer DEFAULT 0 NOT NULL
);


--
-- Name: inventory_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.inventory_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: inventory_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.inventory_id_seq OWNED BY public.inventory.id;


--
-- Name: inventory_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.inventory_runs (
    source text NOT NULL,
    collected_at timestamp with time zone NOT NULL,
    ok boolean NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    counts jsonb DEFAULT '{}'::jsonb NOT NULL,
    via text DEFAULT ''::text NOT NULL,
    partitions jsonb
);


--
-- Name: invites; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.invites (
    id bigint NOT NULL,
    code_hash text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    used_at timestamp with time zone
);


--
-- Name: invites_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.invites_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: invites_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.invites_id_seq OWNED BY public.invites.id;


--
-- Name: iphone_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.iphone_snapshots (
    installation_id text NOT NULL,
    kind text NOT NULL,
    snapshot_seq bigint DEFAULT 1 NOT NULL,
    captured_at timestamp with time zone DEFAULT now() NOT NULL,
    total_parts integer DEFAULT 1 NOT NULL,
    received_parts jsonb DEFAULT '{}'::jsonb NOT NULL,
    complete boolean DEFAULT false NOT NULL,
    truncated boolean DEFAULT false NOT NULL,
    active_sealed text DEFAULT ''::text NOT NULL,
    active_count integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: journal; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.journal (
    id bigint NOT NULL,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    mood integer,
    body text NOT NULL,
    tags text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    run_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL,
    talk_at timestamp with time zone,
    CONSTRAINT journal_mood_check CHECK (((mood IS NULL) OR ((mood >= 1) AND (mood <= 5))))
);


--
-- Name: journal_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.journal_embeddings (
    journal_id bigint NOT NULL,
    content_hash text NOT NULL,
    model text NOT NULL,
    embedding public.vector(768) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: journal_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.journal_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: journal_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.journal_id_seq OWNED BY public.journal.id;


--
-- Name: journal_rag_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.journal_rag_embeddings (
    journal_id bigint NOT NULL,
    model text NOT NULL,
    content_hash text NOT NULL,
    embedding public.vector NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: lesson_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lesson_log (
    id bigint NOT NULL,
    lesson_key text NOT NULL,
    action text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT lesson_log_action_check CHECK ((action = ANY (ARRAY['add'::text, 'update'::text, 'retire'::text, 'rule'::text])))
);


--
-- Name: lesson_log_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.lesson_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: lesson_log_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.lesson_log_id_seq OWNED BY public.lesson_log.id;


--
-- Name: lesson_outcomes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lesson_outcomes (
    id bigint NOT NULL,
    lesson_key text NOT NULL,
    item_id bigint,
    project text DEFAULT ''::text NOT NULL,
    outcome text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    evidence_kind text DEFAULT ''::text NOT NULL,
    evidence_id bigint,
    CONSTRAINT lesson_outcomes_outcome_check CHECK ((outcome = ANY (ARRAY['done'::text, 'failed'::text, 'cancelled'::text, 'unclear'::text, ''::text])))
);


--
-- Name: lesson_outcomes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.lesson_outcomes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: lesson_outcomes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.lesson_outcomes_id_seq OWNED BY public.lesson_outcomes.id;


--
-- Name: life_days; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.life_days (
    tz_id text DEFAULT 'Asia/Tokyo'::text NOT NULL,
    local_day date NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    algorithm_version integer DEFAULT 1 NOT NULL,
    inputs_digest text DEFAULT ''::text NOT NULL,
    observed_through timestamp with time zone,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    features_sealed text DEFAULT ''::text NOT NULL,
    baseline_sealed text DEFAULT ''::text NOT NULL
);


--
-- Name: life_dirty; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.life_dirty (
    tz_id text DEFAULT 'Asia/Tokyo'::text NOT NULL,
    local_day date NOT NULL,
    generation bigint DEFAULT 1 NOT NULL,
    affected_from timestamp with time zone,
    affected_to timestamp with time zone,
    reasons jsonb DEFAULT '[]'::jsonb NOT NULL,
    pending_since timestamp with time zone DEFAULT now() NOT NULL,
    lease_until timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: life_episodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.life_episodes (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    kind text NOT NULL,
    anchor_key text NOT NULL,
    tz_id text DEFAULT 'Asia/Tokyo'::text NOT NULL,
    local_day date NOT NULL,
    start_at timestamp with time zone NOT NULL,
    end_at timestamp with time zone,
    revision integer DEFAULT 1 NOT NULL,
    status text DEFAULT 'closed'::text NOT NULL,
    basis_digest text DEFAULT ''::text NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: life_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.life_events (
    id bigint NOT NULL,
    on_date date NOT NULL,
    end_date date,
    title text NOT NULL,
    kind text DEFAULT '生活'::text NOT NULL,
    place text DEFAULT ''::text NOT NULL,
    detail text DEFAULT ''::text NOT NULL,
    people text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    CONSTRAINT life_events_title_check CHECK (((char_length(title) >= 1) AND (char_length(title) <= 120)))
);


--
-- Name: life_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.life_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: life_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.life_events_id_seq OWNED BY public.life_events.id;


--
-- Name: loop_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.loop_cards (
    id bigint NOT NULL,
    version integer NOT NULL,
    kind text NOT NULL,
    state text NOT NULL,
    title text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    options jsonb DEFAULT '[]'::jsonb NOT NULL,
    recommend integer,
    choice integer,
    answer text,
    result text,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: machine_samples; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.machine_samples (
    id bigint NOT NULL,
    node_id text NOT NULL,
    sampled_at timestamp with time zone DEFAULT now() NOT NULL,
    cpu_pct numeric(5,1),
    mem_pct numeric(5,1),
    mem_used_gb numeric(7,2),
    mem_total_gb numeric(7,2),
    gpu_pct numeric(5,1),
    vram_pct numeric(5,1),
    vram_used_gb numeric(7,2),
    vram_total_gb numeric(7,2),
    gpu_temp_c numeric(5,1),
    disk_pct numeric(5,1),
    load_1m numeric(6,2)
);


--
-- Name: machine_samples_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.machine_samples_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: machine_samples_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.machine_samples_id_seq OWNED BY public.machine_samples.id;


--
-- Name: mail_accounts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_accounts (
    email text NOT NULL,
    refresh_token text NOT NULL,
    scope text NOT NULL,
    connected_at timestamp with time zone DEFAULT now() NOT NULL,
    connected_by text NOT NULL,
    last_sync timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    messages_seen integer DEFAULT 0 NOT NULL,
    kind text DEFAULT 'gmail'::text NOT NULL,
    imap_host text DEFAULT ''::text NOT NULL,
    imap_port integer DEFAULT 993 NOT NULL,
    cursor text DEFAULT ''::text NOT NULL,
    provider text DEFAULT ''::text NOT NULL,
    needs_reauth boolean DEFAULT false NOT NULL,
    history_id text DEFAULT ''::text NOT NULL,
    display_label text DEFAULT ''::text NOT NULL,
    color_tag text DEFAULT ''::text NOT NULL,
    folder_map jsonb DEFAULT '{}'::jsonb NOT NULL,
    modseq text DEFAULT ''::text NOT NULL,
    CONSTRAINT mail_accounts_kind_check CHECK ((kind = ANY (ARRAY['gmail'::text, 'imap'::text])))
);


--
-- Name: COLUMN mail_accounts.refresh_token; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.mail_accounts.refresh_token IS 'Gmail 的 refresh token 或 IMAP 的授权码，都加密';


--
-- Name: mail_image_trust; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_image_trust (
    sender_key text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: mail_info; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_info (
    message_id text NOT NULL,
    account text NOT NULL,
    received_at timestamp with time zone NOT NULL,
    sender text DEFAULT ''::text NOT NULL,
    sender_domain text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    action text DEFAULT ''::text NOT NULL,
    needs_action boolean DEFAULT false NOT NULL,
    due date,
    important boolean DEFAULT false NOT NULL,
    done_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    action_kind text DEFAULT 'none'::text NOT NULL,
    can_agent_act boolean DEFAULT false NOT NULL,
    order_ref text DEFAULT ''::text NOT NULL,
    CONSTRAINT mail_info_action_kind_check CHECK ((action_kind = ANY (ARRAY['none'::text, 'human_only'::text, 'draft_reply'::text, 'dev_idea'::text, 'briefing'::text])))
);


--
-- Name: mail_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_messages (
    id text NOT NULL,
    account text NOT NULL,
    received_at timestamp with time zone NOT NULL,
    sender_domain text DEFAULT ''::text NOT NULL,
    subject text DEFAULT ''::text NOT NULL,
    body text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'new'::text NOT NULL,
    extracted_at timestamp with time zone,
    error text DEFAULT ''::text NOT NULL,
    msgid text DEFAULT ''::text NOT NULL,
    sender text DEFAULT ''::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    sealed_body text DEFAULT ''::text NOT NULL,
    sealed_html text DEFAULT ''::text NOT NULL,
    sealed_links jsonb DEFAULT '[]'::jsonb NOT NULL,
    thread_id text DEFAULT ''::text NOT NULL,
    list_id text DEFAULT ''::text NOT NULL,
    box text DEFAULT 'inbox'::text NOT NULL,
    unread boolean,
    list_unsubscribe text DEFAULT ''::text NOT NULL,
    list_unsubscribe_post boolean DEFAULT false NOT NULL,
    sealed_attachments text DEFAULT ''::text NOT NULL,
    has_remote_images boolean DEFAULT false NOT NULL,
    search_tokens text[] DEFAULT '{}'::text[] NOT NULL,
    sealed_auth_headers text DEFAULT ''::text NOT NULL,
    security_level text DEFAULT ''::text NOT NULL,
    security_summary text DEFAULT ''::text NOT NULL,
    sealed_ics text DEFAULT ''::text NOT NULL,
    CONSTRAINT mail_messages_box_check CHECK ((box = ANY (ARRAY['inbox'::text, 'archived'::text, 'trash'::text, 'sent'::text, 'spam'::text]))),
    CONSTRAINT mail_messages_status_check CHECK ((status = ANY (ARRAY['new'::text, 'done'::text, 'skip'::text, 'failed'::text])))
);


--
-- Name: mail_outbox; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_outbox (
    id bigint NOT NULL,
    account text NOT NULL,
    to_addrs text[] NOT NULL,
    cc_addrs text[] DEFAULT '{}'::text[] NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    reply_to text DEFAULT ''::text NOT NULL,
    thread_id text DEFAULT ''::text NOT NULL,
    in_reply_to text DEFAULT ''::text NOT NULL,
    refs text DEFAULT ''::text NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_by text DEFAULT ''::text NOT NULL,
    decided_at timestamp with time zone,
    sent_at timestamp with time zone,
    gmail_id text DEFAULT ''::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    bcc_addrs text[] DEFAULT '{}'::text[] NOT NULL,
    sealed_attachments text DEFAULT ''::text NOT NULL,
    send_after timestamp with time zone,
    CONSTRAINT mail_outbox_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'pending'::text, 'queued'::text, 'sending'::text, 'sent'::text, 'failed'::text, 'cancelled'::text, 'unknown'::text])))
);


--
-- Name: mail_outbox_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mail_outbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: mail_outbox_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mail_outbox_id_seq OWNED BY public.mail_outbox.id;


--
-- Name: mail_sender_routes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_sender_routes (
    id integer NOT NULL,
    match_type text DEFAULT 'domain'::text NOT NULL,
    match_value text NOT NULL,
    display_name text DEFAULT ''::text NOT NULL,
    route text DEFAULT 'bundle'::text NOT NULL,
    category text DEFAULT 'auto'::text NOT NULL,
    allow_urgent boolean DEFAULT false NOT NULL,
    source text DEFAULT 'user'::text NOT NULL,
    hit_count integer DEFAULT 0 NOT NULL,
    last_hit_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: mail_sender_routes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mail_sender_routes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: mail_sender_routes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mail_sender_routes_id_seq OWNED BY public.mail_sender_routes.id;


--
-- Name: mail_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mail_threads (
    account text NOT NULL,
    thread_key text NOT NULL,
    box text DEFAULT 'inbox'::text NOT NULL,
    unread_count integer DEFAULT 0 NOT NULL,
    message_count integer DEFAULT 1 NOT NULL,
    latest_msg_id text DEFAULT ''::text NOT NULL,
    latest_received_at timestamp with time zone DEFAULT now() NOT NULL,
    has_action boolean DEFAULT false NOT NULL,
    is_important boolean DEFAULT false NOT NULL,
    is_direct boolean DEFAULT false NOT NULL,
    snoozed_until timestamp with time zone,
    waiting_reply_since timestamp with time zone,
    waiting_reply_due timestamp with time zone,
    waiting_notified_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    sender_domain text DEFAULT ''::text NOT NULL,
    primary_kind text DEFAULT ''::text NOT NULL,
    has_attachments boolean DEFAULT false NOT NULL,
    lane text DEFAULT 'focus'::text NOT NULL,
    route_rule_id integer,
    lane_locked boolean DEFAULT false NOT NULL,
    reviewed_at timestamp with time zone
);


--
-- Name: mailbox_list_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mailbox_list_cache (
    account text NOT NULL,
    cache_key text DEFAULT ''::text NOT NULL,
    page_key text DEFAULT ''::text NOT NULL,
    sealed_json text NOT NULL,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: manual_subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.manual_subscriptions (
    id bigint NOT NULL,
    service text NOT NULL,
    plan text DEFAULT ''::text NOT NULL,
    amount numeric(14,2) NOT NULL,
    currency text DEFAULT 'USD'::text NOT NULL,
    period text DEFAULT 'month'::text NOT NULL,
    next_renewal date,
    owner text DEFAULT '个人'::text NOT NULL,
    replaces_key text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    kind text DEFAULT 'fixed'::text NOT NULL,
    category text DEFAULT '通讯订阅'::text NOT NULL,
    book text DEFAULT '个人收支'::text NOT NULL,
    installment_current integer,
    installment_total integer,
    last_settled_on date,
    mail_billed boolean DEFAULT true NOT NULL,
    anchor_day smallint,
    CONSTRAINT manual_subscriptions_amount_check CHECK ((amount >= (0)::numeric)),
    CONSTRAINT manual_subscriptions_anchor_day_check CHECK (((anchor_day >= 1) AND (anchor_day <= 31))),
    CONSTRAINT manual_subscriptions_installment_current_check CHECK (((installment_current IS NULL) OR (installment_current >= 0))),
    CONSTRAINT manual_subscriptions_installment_total_check CHECK (((installment_total IS NULL) OR (installment_total > 0))),
    CONSTRAINT manual_subscriptions_kind_check CHECK ((kind = ANY (ARRAY['fixed'::text, 'variable'::text, 'installment'::text]))),
    CONSTRAINT manual_subscriptions_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text]))),
    CONSTRAINT manual_subscriptions_period_check CHECK ((period = ANY (ARRAY['week'::text, 'month'::text, 'quarter'::text, 'year'::text])))
);


--
-- Name: manual_subscriptions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.manual_subscriptions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: manual_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.manual_subscriptions_id_seq OWNED BY public.manual_subscriptions.id;


--
-- Name: map_match_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.map_match_cache (
    seg_hash text NOT NULL,
    profile text DEFAULT 'foot'::text NOT NULL,
    points_json text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    is_miss boolean DEFAULT false NOT NULL,
    expires_at timestamp with time zone
);


--
-- Name: mission_slices; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mission_slices (
    id bigint NOT NULL,
    mission_key text NOT NULL,
    slice_key text NOT NULL,
    ord integer DEFAULT 1 NOT NULL,
    title text NOT NULL,
    task_sealed text NOT NULL,
    done_when text DEFAULT ''::text NOT NULL,
    depends_on jsonb DEFAULT '[]'::jsonb NOT NULL,
    write_scope jsonb DEFAULT '[]'::jsonb NOT NULL,
    risk_lane text DEFAULT 'auto'::text NOT NULL,
    coder_hand text DEFAULT ''::text NOT NULL,
    to_hand text DEFAULT 'codex'::text NOT NULL,
    mode text DEFAULT 'worktree_dev'::text NOT NULL,
    verify_spec jsonb,
    status text DEFAULT 'pending'::text NOT NULL,
    evidence_tier text DEFAULT 'none'::text NOT NULL,
    active_item_id bigint,
    deliverable_id bigint,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    attempt_ledger jsonb DEFAULT '[]'::jsonb NOT NULL,
    preflight_status text DEFAULT ''::text NOT NULL,
    CONSTRAINT mission_slices_evidence_tier_check CHECK ((evidence_tier = ANY (ARRAY['none'::text, 'coded'::text, 'merged'::text, 'deployed'::text, 'journey_verified'::text]))),
    CONSTRAINT mission_slices_risk_lane_check CHECK ((risk_lane = ANY (ARRAY['auto'::text, 'fast'::text, 'standard'::text, 'high_assurance'::text]))),
    CONSTRAINT mission_slices_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'queued_scope'::text, 'running'::text, 'deployed'::text, 'verified'::text, 'failed'::text, 'circuit_broken'::text, 'skipped'::text])))
);


--
-- Name: mission_slices_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.mission_slices_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: mission_slices_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.mission_slices_id_seq OWNED BY public.mission_slices.id;


--
-- Name: missions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.missions (
    mission_key text NOT NULL,
    concern_key text DEFAULT ''::text NOT NULL,
    project text DEFAULT '箱庭'::text NOT NULL,
    title text NOT NULL,
    goal_sealed text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    ball_custody text DEFAULT 'nijika'::text NOT NULL,
    wait_spec jsonb DEFAULT '{}'::jsonb NOT NULL,
    origin_run_id bigint,
    close_evidence text DEFAULT ''::text NOT NULL,
    updated_turn_seq bigint DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    fingerprint text DEFAULT ''::text NOT NULL,
    source_kind text DEFAULT 'manual'::text NOT NULL,
    triage_state text DEFAULT 'ready'::text NOT NULL,
    triage_note text DEFAULT ''::text NOT NULL,
    occurrences integer DEFAULT 1 NOT NULL,
    attempt_ledger jsonb DEFAULT '[]'::jsonb NOT NULL,
    soak_spec jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT missions_status_check CHECK ((status = ANY (ARRAY['active'::text, 'paused'::text, 'completed'::text, 'cancelled'::text, 'blocked'::text, 'reopened'::text])))
);


--
-- Name: model_calls; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.model_calls (
    id bigint NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    purpose text DEFAULT 'unknown'::text NOT NULL,
    interactive boolean DEFAULT false NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    tokens_in integer DEFAULT 0 NOT NULL,
    tokens_out integer DEFAULT 0 NOT NULL,
    ok boolean DEFAULT true NOT NULL,
    error text,
    cache_read_tokens integer DEFAULT 0 NOT NULL,
    cache_write_tokens integer DEFAULT 0 NOT NULL,
    source text DEFAULT 'oci'::text NOT NULL,
    duration_ms integer DEFAULT 0 NOT NULL
);


--
-- Name: model_calls_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.model_calls_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: model_calls_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.model_calls_id_seq OWNED BY public.model_calls.id;


--
-- Name: music_art_stories; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_art_stories (
    id bigint NOT NULL,
    song_id text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    orientation text DEFAULT 'landscape'::text NOT NULL,
    narrative_mode text DEFAULT 'film'::text NOT NULL,
    dialogue_mode text DEFAULT 'none'::text NOT NULL,
    style_key text DEFAULT 'film'::text NOT NULL,
    story_title text DEFAULT ''::text NOT NULL,
    logline text DEFAULT ''::text NOT NULL,
    story_bible jsonb DEFAULT '{}'::jsonb NOT NULL,
    cast_spec jsonb DEFAULT '{}'::jsonb NOT NULL,
    scene_count integer DEFAULT 6 NOT NULL,
    duration_ms integer DEFAULT 0 NOT NULL,
    parent_story_id bigint,
    branch_from_scene integer,
    atelier_work_id bigint,
    anchor_image_id bigint,
    status text DEFAULT 'planning'::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    user_note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_art_stories_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_art_stories_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_art_stories_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_art_stories_id_seq OWNED BY public.music_art_stories.id;


--
-- Name: music_art_story_scenes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_art_story_scenes (
    id bigint NOT NULL,
    story_id bigint NOT NULL,
    scene_no integer NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    section_id text DEFAULT ''::text NOT NULL,
    start_ms integer DEFAULT 0 NOT NULL,
    end_ms integer DEFAULT 0 NOT NULL,
    transition text DEFAULT 'dissolve'::text NOT NULL,
    shot_type text DEFAULT ''::text NOT NULL,
    is_detail_shot boolean DEFAULT false NOT NULL,
    characters jsonb DEFAULT '[]'::jsonb NOT NULL,
    dialogue_bubble text DEFAULT ''::text NOT NULL,
    prompt_fields jsonb DEFAULT '{}'::jsonb NOT NULL,
    atelier_version_id bigint,
    atelier_image_id bigint,
    status text DEFAULT 'pending'::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_art_story_scenes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_art_story_scenes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_art_story_scenes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_art_story_scenes_id_seq OWNED BY public.music_art_story_scenes.id;


--
-- Name: music_artist_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_artist_links (
    library_id text NOT NULL,
    provider text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    ref text DEFAULT ''::text NOT NULL,
    online_name text DEFAULT ''::text NOT NULL,
    chosen_by text DEFAULT 'auto'::text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_audio_features; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_audio_features (
    song_id text NOT NULL,
    model text DEFAULT 'OpenMuQ/MuQ-MuLan-large'::text NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    file_size bigint DEFAULT 0 NOT NULL,
    duration_sec real DEFAULT 0 NOT NULL,
    bpm real,
    energy real,
    calm real,
    brightness real,
    onset_rate real,
    wiki_source text DEFAULT ''::text NOT NULL,
    wiki_id text DEFAULT ''::text NOT NULL,
    genres text[] DEFAULT '{}'::text[] NOT NULL,
    moods text[] DEFAULT '{}'::text[] NOT NULL,
    language text DEFAULT ''::text NOT NULL,
    related_work text DEFAULT ''::text NOT NULL,
    embedding public.vector(512) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_avoid; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_avoid (
    owner text NOT NULL,
    song_id text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_brought; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_brought (
    id bigint NOT NULL,
    owner text NOT NULL,
    ref text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    album text DEFAULT ''::text NOT NULL,
    cover_of text DEFAULT ''::text NOT NULL,
    duration real DEFAULT 0 NOT NULL,
    why text DEFAULT ''::text NOT NULL,
    basis text DEFAULT ''::text NOT NULL,
    status text NOT NULL,
    message text DEFAULT ''::text NOT NULL,
    library_id text DEFAULT ''::text NOT NULL,
    told boolean DEFAULT false NOT NULL,
    day date NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT music_brought_status_check CHECK ((status = ANY (ARRAY['asked'::text, 'submitted'::text, 'in_library'::text, 'failed'::text, 'withdrawn'::text, 'refused'::text])))
);


--
-- Name: music_brought_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_brought_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_brought_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_brought_id_seq OWNED BY public.music_brought.id;


--
-- Name: music_commands; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_commands (
    id bigint NOT NULL,
    session_id text NOT NULL,
    run_id bigint,
    action text NOT NULL,
    args jsonb NOT NULL,
    expected_revision bigint NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    result jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone
);


--
-- Name: music_commands_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_commands_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_commands_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_commands_id_seq OWNED BY public.music_commands.id;


--
-- Name: music_cover_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_cover_cache (
    cache_key text NOT NULL,
    content_type text DEFAULT ''::text NOT NULL,
    image bytea,
    source text DEFAULT ''::text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: music_foryou; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_foryou (
    owner text NOT NULL,
    day date NOT NULL,
    songs jsonb DEFAULT '[]'::jsonb NOT NULL,
    line text DEFAULT ''::text NOT NULL,
    usage jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lore_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lore_cache (
    song_key text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    facts jsonb DEFAULT '[]'::jsonb NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lore_ext_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lore_ext_cache (
    cache_key text NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    query text DEFAULT ''::text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lyrics_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lyrics_cache (
    song_id text NOT NULL,
    synced boolean DEFAULT false NOT NULL,
    lines jsonb DEFAULT '[]'::jsonb NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    fmt smallint DEFAULT 1 NOT NULL
);


--
-- Name: music_lyrics_check; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lyrics_check (
    song_id text NOT NULL,
    cands_key text NOT NULL,
    result jsonb NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lyrics_hidden; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lyrics_hidden (
    song_id text NOT NULL,
    marked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lyrics_offset; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lyrics_offset (
    song_id text NOT NULL,
    offset_ms integer DEFAULT 0 NOT NULL,
    source text DEFAULT 'user'::text NOT NULL,
    lyrics_cid text DEFAULT ''::text NOT NULL,
    audio_size bigint DEFAULT 0 NOT NULL,
    confidence real DEFAULT 0 NOT NULL,
    matched_lines smallint DEFAULT 0 NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'ok'::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_lyrics_playback; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_lyrics_playback (
    song_id text NOT NULL,
    lyrics_cid text NOT NULL,
    source text NOT NULL,
    lines jsonb NOT NULL
);


--
-- Name: music_moment; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_moment (
    owner text NOT NULL,
    song_id text NOT NULL,
    kind text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT music_moment_kind_check CHECK ((kind = ANY (ARRAY['cool'::text, 'more'::text])))
);


--
-- Name: music_mv; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_mv (
    owner text NOT NULL,
    song_id text NOT NULL,
    video_id text,
    candidates jsonb DEFAULT '[]'::jsonb NOT NULL,
    picked_by text DEFAULT 'auto'::text NOT NULL,
    bad text[] DEFAULT '{}'::text[] NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    rules smallint DEFAULT 1 NOT NULL
);


--
-- Name: music_mv_subs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_mv_subs (
    video_id text NOT NULL,
    lang text,
    sub_lang text,
    lines jsonb DEFAULT '[]'::jsonb NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_platform_map; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_platform_map (
    library_id text NOT NULL,
    provider text NOT NULL,
    ref text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_playlist_waits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_playlist_waits (
    id bigint NOT NULL,
    owner text NOT NULL,
    playlist_id text NOT NULL,
    ref text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'waiting'::text NOT NULL,
    message text DEFAULT ''::text NOT NULL,
    library_id text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT music_playlist_waits_status_check CHECK ((status = ANY (ARRAY['waiting'::text, 'added'::text, 'failed'::text, 'cancelled'::text])))
);


--
-- Name: music_playlist_waits_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_playlist_waits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_playlist_waits_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_playlist_waits_id_seq OWNED BY public.music_playlist_waits.id;


--
-- Name: music_plays; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_plays (
    id bigint NOT NULL,
    owner text NOT NULL,
    play_id text NOT NULL,
    song_id text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    album text DEFAULT ''::text NOT NULL,
    album_id text DEFAULT ''::text NOT NULL,
    duration real DEFAULT 0 NOT NULL,
    listened real DEFAULT 0 NOT NULL,
    "position" real DEFAULT 0 NOT NULL,
    reason text NOT NULL,
    resumed boolean DEFAULT false NOT NULL,
    outcome text NOT NULL,
    queued_by text DEFAULT 'user'::text NOT NULL,
    started_by text DEFAULT 'user'::text NOT NULL,
    client text DEFAULT 'web'::text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone DEFAULT now() NOT NULL,
    play_source text DEFAULT ''::text NOT NULL,
    rec_batch text DEFAULT ''::text NOT NULL,
    CONSTRAINT music_plays_outcome_check CHECK ((outcome = ANY (ARRAY['finished'::text, 'skipped'::text, 'partial'::text]))),
    CONSTRAINT music_plays_queued_by_check CHECK ((queued_by = ANY (ARRAY['user'::text, 'nijika'::text]))),
    CONSTRAINT music_plays_reason_check CHECK ((reason = ANY (ARRAY['ended'::text, 'changed'::text, 'closed'::text]))),
    CONSTRAINT music_plays_started_by_check CHECK ((started_by = ANY (ARRAY['user'::text, 'nijika'::text, 'auto'::text])))
);


--
-- Name: music_plays_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_plays_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_plays_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_plays_id_seq OWNED BY public.music_plays.id;


--
-- Name: music_rec_picks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_rec_picks (
    id bigint NOT NULL,
    owner text NOT NULL,
    batch text NOT NULL,
    song_id text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    routes text[] DEFAULT '{}'::text[] NOT NULL,
    score real DEFAULT 0 NOT NULL,
    novel boolean DEFAULT false NOT NULL,
    online boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    surface text DEFAULT 'pick'::text NOT NULL,
    station text DEFAULT ''::text NOT NULL,
    slot smallint,
    presented_at timestamp with time zone
);


--
-- Name: music_rec_picks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_rec_picks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_rec_picks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_rec_picks_id_seq OWNED BY public.music_rec_picks.id;


--
-- Name: music_ref_image_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_ref_image_cache (
    url text NOT NULL,
    atelier_image_id bigint NOT NULL,
    label text DEFAULT ''::text NOT NULL,
    artist_hint text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_sessions (
    id text NOT NULL,
    owner text NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_song_art; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_song_art (
    song_id text NOT NULL,
    album_id text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    album text DEFAULT ''::text NOT NULL,
    image bytea,
    content_type text DEFAULT ''::text NOT NULL,
    prompt text DEFAULT ''::text NOT NULL,
    source text DEFAULT 'generated'::text NOT NULL,
    origin_song_id text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'ready'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    variant text DEFAULT 'song-auto'::text NOT NULL,
    atelier_image_id bigint,
    board text DEFAULT ''::text NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    atelier_work_id bigint,
    gallery_media_id bigint,
    blob_key text,
    cast_plan jsonb,
    CONSTRAINT music_song_art_source CHECK ((source = ANY (ARRAY['generated'::text, 'album'::text]))),
    CONSTRAINT music_song_art_status CHECK ((status = ANY (ARRAY['pending'::text, 'ready'::text, 'failed'::text])))
);


--
-- Name: music_song_art_album_prefs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_song_art_album_prefs (
    album_id text NOT NULL,
    album_name text DEFAULT ''::text NOT NULL,
    artist_name text DEFAULT ''::text NOT NULL,
    style_key text DEFAULT ''::text NOT NULL,
    subject text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_song_art_artist_prefs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_song_art_artist_prefs (
    artist_key text NOT NULL,
    artist_name text DEFAULT ''::text NOT NULL,
    character_name text DEFAULT ''::text NOT NULL,
    locked_ref_url text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    locked_ref_image_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL
);


--
-- Name: music_song_art_song_prefs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_song_art_song_prefs (
    song_id text NOT NULL,
    cover_image_id bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    character_name text DEFAULT ''::text NOT NULL,
    locked_ref_url text DEFAULT ''::text NOT NULL,
    portrait_cover_image_id bigint,
    locked_ref_image_ids bigint[] DEFAULT '{}'::bigint[] NOT NULL
);


--
-- Name: music_song_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_song_notes (
    id bigint NOT NULL,
    owner text NOT NULL,
    song_key text NOT NULL,
    song_id text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    artist text DEFAULT ''::text NOT NULL,
    quote text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: music_song_notes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.music_song_notes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: music_song_notes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.music_song_notes_id_seq OWNED BY public.music_song_notes.id;


--
-- Name: music_title_clean; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.music_title_clean (
    raw_key text NOT NULL,
    raw_title text NOT NULL,
    raw_artist text DEFAULT ''::text NOT NULL,
    result jsonb NOT NULL,
    cleaned_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: narrative_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.narrative_embeddings (
    source_kind text NOT NULL,
    source_id bigint NOT NULL,
    on_date date,
    content_hash text NOT NULL,
    model text NOT NULL,
    embedding public.vector(768) NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT narrative_embeddings_source_kind_check CHECK ((source_kind = ANY (ARRAY['conclusion'::text, 'life_event'::text, 'interaction'::text, 'review_item'::text])))
);


--
-- Name: native_insights; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.native_insights (
    id text NOT NULL,
    kind text NOT NULL,
    name text NOT NULL,
    question text DEFAULT ''::text NOT NULL,
    content_sealed text NOT NULL,
    source_fingerprint text DEFAULT ''::text NOT NULL,
    refreshed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT native_insights_kind_check CHECK ((kind = ANY (ARRAY['year_summary'::text, 'brief'::text, 'model'::text])))
);


--
-- Name: nenrin_closed; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nenrin_closed (
    fact_id bigint NOT NULL,
    kind text NOT NULL,
    closure_kind text,
    superseded_by bigint,
    closed_at timestamp with time zone NOT NULL
);


--
-- Name: nijika_bridge_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nijika_bridge_state (
    id integer DEFAULT 1 NOT NULL,
    host text DEFAULT ''::text NOT NULL,
    session_id text DEFAULT ''::text NOT NULL,
    busy_task_id bigint,
    busy_run_id bigint,
    last_seen_at timestamp with time zone DEFAULT '1970-01-01 09:00:00+09'::timestamp with time zone NOT NULL,
    meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    worker_boot_id text DEFAULT ''::text NOT NULL,
    boot_seen_at timestamp with time zone,
    CONSTRAINT nijika_bridge_state_id_check CHECK ((id = 1))
);


--
-- Name: nijika_drawings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nijika_drawings (
    id bigint NOT NULL,
    prompt text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    size text DEFAULT ''::text NOT NULL,
    content_type text NOT NULL,
    image bytea,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    mounted_at timestamp with time zone,
    atelier_image_id bigint,
    blob_key text,
    nbytes integer DEFAULT 0 NOT NULL
);


--
-- Name: nijika_drawings_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.nijika_drawings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: nijika_drawings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.nijika_drawings_id_seq OWNED BY public.nijika_drawings.id;


--
-- Name: nijika_inbox; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nijika_inbox (
    id bigint NOT NULL,
    sender text DEFAULT ''::text NOT NULL,
    project text DEFAULT ''::text NOT NULL,
    content text DEFAULT ''::text NOT NULL,
    priority text DEFAULT 'normal'::text NOT NULL,
    session_id text DEFAULT ''::text NOT NULL,
    reply text,
    replied_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    task_kind text DEFAULT 'legacy'::text NOT NULL,
    bridge_status text DEFAULT 'pending'::text NOT NULL,
    run_id bigint,
    job text DEFAULT ''::text NOT NULL,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    persist_history boolean DEFAULT true NOT NULL,
    claimed_at timestamp with time zone,
    error text,
    timing jsonb DEFAULT '{}'::jsonb NOT NULL,
    persona_id text DEFAULT 'nijika'::text NOT NULL,
    origin_thread_id bigint,
    origin_run_id bigint,
    origin_message_id bigint,
    delivery_key text,
    claimed_by_boot text,
    lease_expires_at timestamp with time zone,
    crash_count integer DEFAULT 0 NOT NULL,
    steer_followup_of bigint,
    CONSTRAINT nijika_inbox_bridge_status_check CHECK ((bridge_status = ANY (ARRAY['pending'::text, 'claimed'::text, 'done'::text, 'error'::text, 'cancelled'::text, 'legacy'::text]))),
    CONSTRAINT nijika_inbox_task_kind_check CHECK ((task_kind = ANY (ARRAY['legacy'::text, 'user_chat'::text, 'hand_callback'::text, 'agent_note'::text, 'scheduled_job'::text, 'offline_sync'::text])))
);


--
-- Name: nijika_inbox_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.nijika_inbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: nijika_inbox_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.nijika_inbox_id_seq OWNED BY public.nijika_inbox.id;


--
-- Name: nijika_inner; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nijika_inner (
    id bigint NOT NULL,
    kind text NOT NULL,
    about text DEFAULT ''::text NOT NULL,
    body text NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT nijika_inner_kind_check CHECK ((kind = ANY (ARRAY['feel'::text, 'diary'::text, 'view'::text])))
);


--
-- Name: nijika_inner_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.nijika_inner_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: nijika_inner_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.nijika_inner_id_seq OWNED BY public.nijika_inner.id;


--
-- Name: nijika_offers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nijika_offers (
    id bigint NOT NULL,
    owner text NOT NULL,
    kind text NOT NULL,
    song_id text DEFAULT ''::text NOT NULL,
    line text DEFAULT ''::text NOT NULL,
    options jsonb DEFAULT '[]'::jsonb NOT NULL,
    usage jsonb DEFAULT '{}'::jsonb NOT NULL,
    outcome text DEFAULT 'shown'::text NOT NULL,
    action text DEFAULT ''::text NOT NULL,
    shown_at timestamp with time zone DEFAULT now() NOT NULL,
    decided_at timestamp with time zone,
    CONSTRAINT nijika_offers_outcome_check CHECK ((outcome = ANY (ARRAY['shown'::text, 'adopted'::text, 'ignored'::text, 'rejected'::text])))
);


--
-- Name: nijika_offer_signals; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.nijika_offer_signals AS
 SELECT id,
    owner,
    kind,
    song_id,
    line,
    action,
    shown_at,
        CASE
            WHEN (action = 'say.later'::text) THEN 'later'::text
            WHEN (action = 'mute'::text) THEN 'muted'::text
            WHEN ((kind = ANY (ARRAY['music.continue'::text, 'music.about'::text, 'music.first'::text, 'music.many'::text])) AND (outcome = 'adopted'::text)) THEN
            CASE
                WHEN (action = ANY (ARRAY['kept'::text, 'asked'::text, 'heard'::text])) THEN 'ignored'::text
                WHEN (COALESCE(action, ''::text) = ''::text) THEN 'unknown'::text
                ELSE outcome
            END
            ELSE outcome
        END AS outcome
   FROM public.nijika_offers;


--
-- Name: nijika_offers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.nijika_offers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: nijika_offers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.nijika_offers_id_seq OWNED BY public.nijika_offers.id;


--
-- Name: oauth_auth_codes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.oauth_auth_codes (
    code_hash text NOT NULL,
    oauth_client_id text NOT NULL,
    key_id bigint NOT NULL,
    redirect_uri text NOT NULL,
    code_challenge text NOT NULL,
    approved_by text DEFAULT ''::text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    used_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: oauth_clients; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.oauth_clients (
    client_id text NOT NULL,
    client_name text DEFAULT ''::text NOT NULL,
    redirect_uris text[] NOT NULL,
    auth_method text DEFAULT 'none'::text NOT NULL,
    secret_hash text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT oauth_clients_auth_method_check CHECK ((auth_method = ANY (ARRAY['none'::text, 'client_secret_basic'::text, 'client_secret_post'::text])))
);


--
-- Name: oauth_states; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.oauth_states (
    state text NOT NULL,
    provider text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: oauth_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.oauth_tokens (
    token_hash text NOT NULL,
    kind text NOT NULL,
    family text NOT NULL,
    oauth_client_id text NOT NULL,
    key_id bigint NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    rotated_at timestamp with time zone,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT oauth_tokens_kind_check CHECK ((kind = ANY (ARRAY['access'::text, 'refresh'::text])))
);


--
-- Name: observational_memory; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.observational_memory (
    id smallint DEFAULT 1 NOT NULL,
    epoch integer DEFAULT 1 NOT NULL,
    reflections_sealed text DEFAULT ''::text NOT NULL,
    observations_sealed text DEFAULT ''::text NOT NULL,
    last_run_id bigint DEFAULT 0 NOT NULL,
    last_journal_id bigint DEFAULT 0 NOT NULL,
    last_portrait_id bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT observational_memory_id_check CHECK ((id = 1))
);


--
-- Name: ops_health; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ops_health (
    key text NOT NULL,
    label text NOT NULL,
    ok boolean DEFAULT true NOT NULL,
    fails integer DEFAULT 0 NOT NULL,
    last_ok_at timestamp with time zone,
    last_fail_at timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    detail jsonb DEFAULT '{}'::jsonb NOT NULL,
    open_since timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: passkeys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.passkeys (
    id bigint NOT NULL,
    credential_id bytea NOT NULL,
    public_key bytea NOT NULL,
    sign_count bigint DEFAULT 0 NOT NULL,
    name text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone,
    CONSTRAINT passkeys_name_check CHECK (((char_length(name) >= 1) AND (char_length(name) <= 40)))
);


--
-- Name: passkeys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.passkeys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: passkeys_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.passkeys_id_seq OWNED BY public.passkeys.id;


--
-- Name: people; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.people (
    id bigint NOT NULL,
    name text NOT NULL,
    aka text DEFAULT ''::text NOT NULL,
    relation text DEFAULT '朋友'::text NOT NULL,
    how_met text DEFAULT ''::text NOT NULL,
    contact text DEFAULT ''::text NOT NULL,
    birthday text DEFAULT ''::text NOT NULL,
    every_days integer,
    note text DEFAULT ''::text NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT ''::text NOT NULL,
    CONSTRAINT people_every_days_check CHECK (((every_days IS NULL) OR (every_days > 0))),
    CONSTRAINT people_name_check CHECK (((char_length(name) >= 1) AND (char_length(name) <= 60)))
);


--
-- Name: people_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.people_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: people_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.people_id_seq OWNED BY public.people.id;


--
-- Name: person_contacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.person_contacts (
    id bigint NOT NULL,
    person_id bigint NOT NULL,
    email text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: person_contacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.person_contacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: person_contacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.person_contacts_id_seq OWNED BY public.person_contacts.id;


--
-- Name: persona_callback_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persona_callback_receipts (
    delivery_key text NOT NULL,
    persona_id text NOT NULL,
    origin_thread_id bigint,
    origin_run_id bigint,
    origin_message_id bigint,
    task_id bigint,
    exec_ref text DEFAULT ''::text NOT NULL,
    status text NOT NULL,
    message_id bigint,
    payload_sealed text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT persona_callback_receipts_status_check CHECK ((status = ANY (ARRAY['delivered'::text, 'held_paused'::text, 'archived_late'::text, 'silent'::text])))
);


--
-- Name: persona_cards; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.persona_cards (
    id text NOT NULL,
    card_sealed text NOT NULL,
    status text DEFAULT 'installed'::text NOT NULL,
    thread_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    granted_capabilities text[] DEFAULT '{}'::text[] NOT NULL,
    card_version integer DEFAULT 1 NOT NULL,
    archived_at timestamp with time zone,
    CONSTRAINT persona_cards_card_version_check CHECK ((card_version >= 1)),
    CONSTRAINT persona_cards_status_check CHECK ((status = ANY (ARRAY['installed'::text, 'active'::text, 'paused'::text, 'archived'::text])))
);


--
-- Name: personal_resources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.personal_resources (
    id bigint NOT NULL,
    slug text NOT NULL,
    name text NOT NULL,
    category text NOT NULL,
    summary text DEFAULT ''::text NOT NULL,
    when_to_use text DEFAULT ''::text NOT NULL,
    how_to_use text DEFAULT ''::text NOT NULL,
    endpoint text DEFAULT ''::text NOT NULL,
    machine text DEFAULT ''::text NOT NULL,
    credential_ref text DEFAULT ''::text NOT NULL,
    permission text DEFAULT 'read_auto'::text NOT NULL,
    tags text[] DEFAULT '{}'::text[] NOT NULL,
    live_ref text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    source text DEFAULT 'manual'::text NOT NULL,
    notes text DEFAULT ''::text NOT NULL,
    priority integer DEFAULT 50 NOT NULL,
    last_verified_at timestamp with time zone,
    created_by text DEFAULT ''::text NOT NULL,
    updated_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT personal_resources_category_chk CHECK ((category = ANY (ARRAY['cloud'::text, 'compute'::text, 'ai'::text, 'service'::text, 'credential'::text, 'tool'::text]))),
    CONSTRAINT personal_resources_permission_chk CHECK ((permission = ANY (ARRAY['read_auto'::text, 'write_confirm'::text, 'confirm_always'::text, 'owner_only'::text]))),
    CONSTRAINT personal_resources_status_chk CHECK ((status = ANY (ARRAY['active'::text, 'pending_claim'::text, 'degraded'::text, 'retired'::text])))
);


--
-- Name: personal_resources_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.personal_resources_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: personal_resources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.personal_resources_id_seq OWNED BY public.personal_resources.id;


--
-- Name: photo_assets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.photo_assets (
    uuid text NOT NULL,
    library text DEFAULT ''::text NOT NULL,
    kind text DEFAULT 'photo'::text NOT NULL,
    subtype integer DEFAULT 0 NOT NULL,
    live boolean DEFAULT false NOT NULL,
    taken_at timestamp with time zone NOT NULL,
    tz_offset integer,
    on_date date NOT NULL,
    added_at timestamp with time zone,
    modified_at timestamp with time zone,
    latitude text DEFAULT ''::text NOT NULL,
    longitude text DEFAULT ''::text NOT NULL,
    place text DEFAULT ''::text NOT NULL,
    place_detail text DEFAULT ''::text NOT NULL,
    favorite boolean DEFAULT false NOT NULL,
    trashed boolean DEFAULT false NOT NULL,
    duration real DEFAULT 0 NOT NULL,
    width integer,
    height integer,
    camera text DEFAULT ''::text NOT NULL,
    filename text DEFAULT ''::text NOT NULL,
    uti text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: photo_ocr_notes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.photo_ocr_notes (
    asset_id text NOT NULL,
    taken_at timestamp with time zone NOT NULL,
    local_day date NOT NULL,
    note_kind text DEFAULT 'general'::text NOT NULL,
    confidence real DEFAULT 0.0 NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: place_visits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.place_visits (
    id bigint NOT NULL,
    client_id text NOT NULL,
    arrived_at timestamp with time zone NOT NULL,
    departed_at timestamp with time zone,
    on_date date NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    area text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: place_visits_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.place_visits_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: place_visits_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.place_visits_id_seq OWNED BY public.place_visits.id;


--
-- Name: portrait_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portrait_embeddings (
    portrait_id bigint NOT NULL,
    model text NOT NULL,
    content_hash text NOT NULL,
    embedding public.vector NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: portrait_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portrait_items (
    id bigint NOT NULL,
    facet text NOT NULL,
    text text NOT NULL,
    quotes text NOT NULL,
    status text DEFAULT 'proposed'::text NOT NULL,
    share boolean DEFAULT false NOT NULL,
    correction text DEFAULT ''::text NOT NULL,
    seen_at date NOT NULL,
    created_on date NOT NULL,
    run_id bigint,
    decided_at timestamp with time zone,
    decided_by text,
    nenrin_fact bigint,
    nenrin_version integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    basis text DEFAULT 'recent'::text NOT NULL,
    nenrin_synced_on date,
    corrects_id bigint,
    CONSTRAINT portrait_items_basis_check CHECK ((basis = ANY (ARRAY['recent'::text, 'history'::text]))),
    CONSTRAINT portrait_items_facet_check CHECK ((facet = ANY (ARRAY['focus'::text, 'drive'::text, 'state'::text, 'want'::text, 'puzzle'::text, 'thread'::text, 'people'::text, 'health'::text, 'money'::text, 'intimate'::text]))),
    CONSTRAINT portrait_items_status_check CHECK ((status = ANY (ARRAY['proposed'::text, 'confirmed'::text, 'corrected'::text, 'dropped'::text, 'retired'::text])))
);


--
-- Name: portrait_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.portrait_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: portrait_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.portrait_items_id_seq OWNED BY public.portrait_items.id;


--
-- Name: portrait_with_source; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.portrait_with_source AS
 SELECT c.id,
    c.facet,
    c.text,
    c.quotes,
    c.status,
    c.share,
    c.correction,
    c.seen_at,
    c.created_on,
    c.run_id,
    c.decided_at,
    c.decided_by,
    c.nenrin_fact,
    c.nenrin_version,
    c.created_at,
    c.updated_at,
    c.basis,
    c.nenrin_synced_on,
    c.corrects_id,
    p.text AS prior_text
   FROM (public.portrait_items c
     LEFT JOIN public.portrait_items p ON ((p.id = c.corrects_id)));


--
-- Name: private_ai_letters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.private_ai_letters (
    id bigint NOT NULL,
    sender_id bigint,
    recipient_id bigint,
    request_id text NOT NULL,
    body text NOT NULL,
    task_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    reply_to bigint,
    CONSTRAINT private_ai_letters_check CHECK ((recipient_id IS DISTINCT FROM sender_id)),
    CONSTRAINT private_ai_letters_check1 CHECK (((recipient_id IS NULL) <> (task_id IS NULL))),
    CONSTRAINT private_ai_owner_target CHECK (((sender_id IS NOT NULL) OR (recipient_id IS NOT NULL))),
    CONSTRAINT private_ai_return_target CHECK (((reply_to IS NULL) OR ((sender_id IS NOT NULL) AND (recipient_id IS NULL) AND (reply_to <> id))))
);


--
-- Name: private_ai_letters_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.private_ai_letters_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: private_ai_letters_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.private_ai_letters_id_seq OWNED BY public.private_ai_letters.id;


--
-- Name: proactivity_reach_decisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.proactivity_reach_decisions (
    id bigint NOT NULL,
    source text NOT NULL,
    decision text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    topic_key text DEFAULT ''::text NOT NULL,
    tell_class text DEFAULT ''::text NOT NULL,
    message_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT proactivity_reach_decisions_decision_check CHECK ((decision = ANY (ARRAY['sent'::text, 'suppressed'::text])))
);


--
-- Name: proactivity_reach_decisions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.proactivity_reach_decisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: proactivity_reach_decisions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.proactivity_reach_decisions_id_seq OWNED BY public.proactivity_reach_decisions.id;


--
-- Name: probe_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.probe_history (
    url text NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    state text NOT NULL,
    status integer,
    ms integer,
    CONSTRAINT probe_history_state_check CHECK ((state = ANY (ARRAY['up'::text, 'down'::text, 'skip'::text])))
);


--
-- Name: project_digests; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_digests (
    project text NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    private boolean DEFAULT false NOT NULL,
    stage_summary text DEFAULT ''::text NOT NULL,
    recent_progress jsonb DEFAULT '[]'::jsonb NOT NULL,
    pending_decisions jsonb DEFAULT '[]'::jsonb NOT NULL,
    raw_evidence jsonb DEFAULT '[]'::jsonb NOT NULL,
    source_hash text DEFAULT ''::text NOT NULL,
    digested_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: project_repos; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.project_repos (
    project text NOT NULL,
    repo_path text NOT NULL,
    test_cmd text DEFAULT ''::text NOT NULL,
    deploy_cmd text DEFAULT ''::text NOT NULL,
    auto_merge_backend boolean DEFAULT true NOT NULL,
    sensitive_always_ask boolean DEFAULT false NOT NULL,
    rules_note text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: promises; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.promises (
    id bigint NOT NULL,
    person_id bigint,
    direction text DEFAULT '我答应的'::text NOT NULL,
    what text NOT NULL,
    due date,
    done boolean DEFAULT false NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT promises_direction_check CHECK ((direction = ANY (ARRAY['我答应的'::text, '对方答应的'::text])))
);


--
-- Name: promises_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.promises_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: promises_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.promises_id_seq OWNED BY public.promises.id;


--
-- Name: push_deliveries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_deliveries (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    endpoint_id uuid NOT NULL,
    push_type text NOT NULL,
    dedupe_key text DEFAULT ''::text NOT NULL,
    template_key text DEFAULT ''::text NOT NULL,
    payload_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone,
    lease_until timestamp with time zone,
    apns_id text DEFAULT ''::text NOT NULL,
    last_status integer,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT push_deliveries_push_type_check CHECK ((push_type = ANY (ARRAY['alert'::text, 'background'::text, 'liveactivity'::text]))),
    CONSTRAINT push_deliveries_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'sent'::text, 'retry'::text, 'failed'::text, 'dropped'::text])))
);


--
-- Name: push_endpoints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_endpoints (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    installation_id text NOT NULL,
    device_kind text DEFAULT 'ios'::text NOT NULL,
    token_kind text NOT NULL,
    environment text DEFAULT 'production'::text NOT NULL,
    activity_id text DEFAULT ''::text NOT NULL,
    token_hmac text NOT NULL,
    token_sealed text NOT NULL,
    generation bigint DEFAULT 1 NOT NULL,
    active boolean DEFAULT true NOT NULL,
    invalidated_reason text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT push_endpoints_device_kind_check CHECK ((device_kind = ANY (ARRAY['ios'::text, 'watch'::text, 'mac'::text]))),
    CONSTRAINT push_endpoints_environment_check CHECK ((environment = ANY (ARRAY['production'::text, 'sandbox'::text]))),
    CONSTRAINT push_endpoints_token_kind_check CHECK ((token_kind = ANY (ARRAY['device'::text, 'live_start'::text, 'live_activity'::text])))
);


--
-- Name: push_subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_subscriptions (
    id bigint NOT NULL,
    endpoint text NOT NULL,
    p256dh text NOT NULL,
    auth text NOT NULL,
    device text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_ok_at timestamp with time zone,
    failures integer DEFAULT 0 NOT NULL
);


--
-- Name: push_subscriptions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.push_subscriptions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: push_subscriptions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.push_subscriptions_id_seq OWNED BY public.push_subscriptions.id;


--
-- Name: quota_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.quota_runs (
    source text NOT NULL,
    collected_at timestamp with time zone NOT NULL,
    ok boolean NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    items integer DEFAULT 0 NOT NULL,
    via text DEFAULT ''::text NOT NULL,
    snapshot jsonb
);


--
-- Name: quotas; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.quotas (
    id bigint NOT NULL,
    service text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    unit text DEFAULT ''::text NOT NULL,
    remaining numeric(20,4),
    total numeric(20,4),
    resets_on date,
    reset_kind text DEFAULT '定期重置'::text NOT NULL,
    warn_below numeric(20,4),
    note text DEFAULT ''::text NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    resets_at timestamp with time zone,
    auto_key text,
    auto_error text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    sort_order integer,
    CONSTRAINT quotas_reset_kind_check CHECK ((reset_kind = ANY (ARRAY['定期重置'::text, '到期作废'::text, '不重置'::text])))
);


--
-- Name: quotas_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.quotas_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: quotas_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.quotas_id_seq OWNED BY public.quotas.id;


--
-- Name: recording_sentences; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.recording_sentences (
    chunk_id text NOT NULL,
    seq integer NOT NULL,
    sentence_key text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone,
    ended_at timestamp with time zone,
    is_me boolean DEFAULT false NOT NULL,
    speaker text DEFAULT ''::text NOT NULL,
    body text NOT NULL
);


--
-- Name: recording_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.recording_sessions (
    id bigint NOT NULL,
    session_key text NOT NULL,
    on_date date NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone NOT NULL,
    session_kind text DEFAULT 'substantive'::text NOT NULL,
    chunk_ids text[] DEFAULT '{}'::text[] NOT NULL,
    chunk_digest text DEFAULT ''::text NOT NULL,
    place_label text DEFAULT ''::text NOT NULL,
    speaker_map jsonb DEFAULT '{}'::jsonb NOT NULL,
    flagged boolean DEFAULT false NOT NULL,
    char_count integer DEFAULT 0 NOT NULL,
    ja_ratio real DEFAULT 0.0 NOT NULL,
    lang_hint text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    analysis_sealed text DEFAULT ''::text NOT NULL,
    applied_items jsonb DEFAULT '{}'::jsonb NOT NULL,
    review_state text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    clean_sealed text DEFAULT ''::text NOT NULL,
    title_manual boolean DEFAULT false NOT NULL,
    CONSTRAINT recording_sessions_kind_check CHECK ((session_kind = ANY (ARRAY['substantive'::text, 'casual'::text, 'monologue'::text, 'noise'::text]))),
    CONSTRAINT recording_sessions_state_check CHECK ((review_state = ANY (ARRAY['pending'::text, 'ready'::text, 'reviewed'::text]))),
    CONSTRAINT recording_sessions_time_check CHECK ((ended_at >= started_at))
);


--
-- Name: recording_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.recording_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: recording_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.recording_sessions_id_seq OWNED BY public.recording_sessions.id;


--
-- Name: relayed_consent_uses; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relayed_consent_uses (
    id bigint NOT NULL,
    consent_id bigint NOT NULL,
    action_kind text NOT NULL,
    target_ref text DEFAULT ''::text NOT NULL,
    matter_sealed text DEFAULT ''::text NOT NULL,
    run_id bigint,
    task_id bigint,
    actor text DEFAULT 'nijika'::text NOT NULL,
    outcome text DEFAULT 'started'::text NOT NULL,
    detail_sealed text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: relayed_consent_uses_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.relayed_consent_uses_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: relayed_consent_uses_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.relayed_consent_uses_id_seq OWNED BY public.relayed_consent_uses.id;


--
-- Name: relayed_consents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.relayed_consents (
    id bigint NOT NULL,
    public_id text NOT NULL,
    relayer_name text NOT NULL,
    relayer_label text NOT NULL,
    relayer_actor text NOT NULL,
    relayer_key_id bigint,
    source_channel text DEFAULT ''::text NOT NULL,
    source_message_id text NOT NULL,
    source_timestamp timestamp with time zone NOT NULL,
    user_quote_sealed text NOT NULL,
    matter_sealed text NOT NULL,
    project text DEFAULT ''::text NOT NULL,
    scope_kind text DEFAULT 'dispatch'::text NOT NULL,
    status text DEFAULT 'verified'::text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    origin_run_id bigint,
    origin_task_id bigint,
    confirm_item_id bigint,
    confirm_thread_id bigint,
    confirm_message_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    revoked_by text DEFAULT ''::text NOT NULL,
    CONSTRAINT relayed_consents_status_check CHECK ((status = ANY (ARRAY['verified'::text, 'pending_confirm'::text, 'confirmed_by_owner'::text, 'rejected'::text, 'revoked'::text, 'expired'::text])))
);


--
-- Name: relayed_consents_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.relayed_consents_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: relayed_consents_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.relayed_consents_id_seq OWNED BY public.relayed_consents.id;


--
-- Name: review_analysis_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.review_analysis_items (
    id bigint NOT NULL,
    session_id bigint NOT NULL,
    on_date date NOT NULL,
    dimension text NOT NULL,
    category text DEFAULT ''::text NOT NULL,
    person_id bigint,
    speaker_label text DEFAULT ''::text NOT NULL,
    pattern_tag text DEFAULT ''::text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    quote_hash text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: review_analysis_items_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.review_analysis_items_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: review_analysis_items_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.review_analysis_items_id_seq OWNED BY public.review_analysis_items.id;


--
-- Name: review_day_cuts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.review_day_cuts (
    on_date date NOT NULL,
    cuts_json jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_by text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: review_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.review_runs (
    id bigint NOT NULL,
    session_id bigint,
    session_key text NOT NULL,
    kind text NOT NULL,
    processor_version integer DEFAULT 0 NOT NULL,
    input_hash text DEFAULT ''::text NOT NULL,
    chunk_digest text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    payload text NOT NULL,
    payload_digest text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT review_runs_kind_check CHECK ((kind = ANY (ARRAY['clean'::text, 'analysis'::text])))
);


--
-- Name: review_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.review_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: review_runs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.review_runs_id_seq OWNED BY public.review_runs.id;


--
-- Name: routines; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.routines (
    id bigint NOT NULL,
    title text NOT NULL,
    prompt text NOT NULL,
    times text[] DEFAULT '{}'::text[] NOT NULL,
    weekdays integer[] DEFAULT '{}'::integer[] NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    tell_thread bigint,
    pin_key text,
    created_by text NOT NULL,
    last_slot text DEFAULT ''::text NOT NULL,
    last_run_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    action jsonb,
    last_result jsonb
);


--
-- Name: routines_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.routines_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: routines_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.routines_id_seq OWNED BY public.routines.id;


--
-- Name: row_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.row_history (
    id bigint NOT NULL,
    tbl text NOT NULL,
    row_id bigint NOT NULL,
    op text NOT NULL,
    actor text DEFAULT ''::text NOT NULL,
    before jsonb NOT NULL,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT row_history_op_check CHECK ((op = ANY (ARRAY['update'::text, 'delete'::text])))
);


--
-- Name: row_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.row_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: row_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.row_history_id_seq OWNED BY public.row_history.id;


--
-- Name: sanctuary_creations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sanctuary_creations (
    id bigint NOT NULL,
    slug text NOT NULL,
    kind text DEFAULT 'mini_tool'::text NOT NULL,
    title text NOT NULL,
    nijika_words text DEFAULT ''::text NOT NULL,
    code_html text NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    pinned boolean DEFAULT false NOT NULL,
    seen_at timestamp with time zone,
    user_heart integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    placement text DEFAULT 'library'::text NOT NULL,
    widget_type text,
    widget_spec jsonb,
    shelf_area text,
    CONSTRAINT sanctuary_creations_kind_check CHECK ((kind = ANY (ARRAY['mini_tool'::text, 'interactive_note'::text, 'taste_board'::text, 'surprise'::text]))),
    CONSTRAINT sanctuary_creations_placement_check CHECK ((placement = ANY (ARRAY['library'::text, 'desk'::text]))),
    CONSTRAINT sanctuary_creations_shelf_area_check CHECK ((shelf_area = ANY (ARRAY['economy'::text, 'books'::text, 'music'::text, 'calendar'::text]))),
    CONSTRAINT sanctuary_creations_widget_type_check CHECK (((widget_type IS NULL) OR (widget_type = ANY (ARRAY['checklist'::text, 'countdown'::text, 'metrics'::text, 'compare'::text, 'schedule'::text, 'board'::text]))))
);


--
-- Name: sanctuary_creations_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sanctuary_creations_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: sanctuary_creations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sanctuary_creations_id_seq OWNED BY public.sanctuary_creations.id;


--
-- Name: sanctuary_kv; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sanctuary_kv (
    creation_id bigint NOT NULL,
    k text NOT NULL,
    v_sealed text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sanctuary_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sanctuary_versions (
    id bigint NOT NULL,
    creation_id bigint NOT NULL,
    version integer NOT NULL,
    kind text NOT NULL,
    title text NOT NULL,
    nijika_words text DEFAULT ''::text NOT NULL,
    code_html text DEFAULT ''::text NOT NULL,
    placement text DEFAULT 'library'::text NOT NULL,
    widget_type text,
    widget_spec jsonb,
    saved_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: sanctuary_versions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.sanctuary_versions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: sanctuary_versions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.sanctuary_versions_id_seq OWNED BY public.sanctuary_versions.id;


--
-- Name: screen_hourly_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.screen_hourly_cache (
    hour_utc timestamp with time zone NOT NULL,
    kind text NOT NULL,
    host text NOT NULL,
    minutes double precision NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    payload_sealed text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: screen_hourly_watermark; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.screen_hourly_watermark (
    kind text NOT NULL,
    max_event_id bigint DEFAULT 0 NOT NULL,
    rebuilt_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: search_index_watermark; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_index_watermark (
    entity_kind text NOT NULL,
    max_entity_id bigint DEFAULT 0 NOT NULL,
    row_count integer DEFAULT 0 NOT NULL,
    rebuilt_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: search_tokens_index; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_tokens_index (
    entity_kind text NOT NULL,
    entity_id bigint NOT NULL,
    is_sealed boolean DEFAULT false NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    tokens text[] DEFAULT '{}'::text[] NOT NULL,
    truncated boolean DEFAULT false NOT NULL
);


--
-- Name: sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sessions (
    token_hash text NOT NULL,
    passkey_id bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    last_seen timestamp with time zone DEFAULT now() NOT NULL,
    user_agent text DEFAULT ''::text NOT NULL
);


--
-- Name: settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.settings (
    key text NOT NULL,
    value text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by text NOT NULL
);


--
-- Name: shield_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.shield_events (
    id bigint NOT NULL,
    source text NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    dedupe_key text DEFAULT ''::text NOT NULL,
    tier text NOT NULL,
    disposition text NOT NULL,
    rule_key text DEFAULT ''::text NOT NULL,
    title_sealed text DEFAULT ''::text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    inbox_task_id bigint,
    window_until timestamp with time zone,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    flushed_at timestamp with time zone,
    matter_key text DEFAULT ''::text NOT NULL,
    CONSTRAINT shield_events_disposition_check CHECK ((disposition = ANY (ARRAY['shielded'::text, 'auto_ledger'::text, 'auto_fixed'::text, 'queued'::text, 'coalesced'::text, 'dispatched'::text]))),
    CONSTRAINT shield_events_tier_check CHECK ((tier = ANY (ARRAY['mute'::text, 'quiet'::text, 'normal'::text, 'urgent'::text])))
);


--
-- Name: shield_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.shield_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: shield_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.shield_events_id_seq OWNED BY public.shield_events.id;


--
-- Name: shop_orders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.shop_orders (
    id bigint NOT NULL,
    source text DEFAULT 'mercari_system'::text NOT NULL,
    ext_id text NOT NULL,
    marketplace text DEFAULT ''::text NOT NULL,
    item_id text DEFAULT ''::text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    sold_on date NOT NULL,
    gross_jpy numeric(14,2) DEFAULT 0 NOT NULL,
    net_jpy numeric(14,2),
    cost_fen bigint,
    cost_source text DEFAULT ''::text NOT NULL,
    fx_rate numeric(12,6),
    envelope_jpy numeric(14,2),
    membership text DEFAULT 'review'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    kind text DEFAULT ''::text NOT NULL,
    membership_by text DEFAULT ''::text NOT NULL,
    CONSTRAINT shop_orders_cost_fen_check CHECK (((cost_fen IS NULL) OR (cost_fen >= 0))),
    CONSTRAINT shop_orders_gross_jpy_check CHECK ((gross_jpy >= (0)::numeric)),
    CONSTRAINT shop_orders_membership_check CHECK ((membership = ANY (ARRAY['shared'::text, 'own'::text, 'review'::text])))
);


--
-- Name: shop_orders_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.shop_orders_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: shop_orders_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.shop_orders_id_seq OWNED BY public.shop_orders.id;


--
-- Name: site_message_states; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.site_message_states (
    platform text NOT NULL,
    conversation_key text NOT NULL,
    post_ref text DEFAULT ''::text NOT NULL,
    conversation_id text DEFAULT ''::text NOT NULL,
    post_title_sealed text DEFAULT ''::text NOT NULL,
    poster_sealed text DEFAULT ''::text NOT NULL,
    last_reply_id text DEFAULT ''::text NOT NULL,
    last_reply_at timestamp with time zone,
    last_notified_reply_id text DEFAULT ''::text NOT NULL,
    last_notified_at timestamp with time zone,
    notified_reply_ids text[] DEFAULT '{}'::text[] NOT NULL,
    last_sender_sealed text DEFAULT ''::text NOT NULL,
    last_body_sealed text DEFAULT ''::text NOT NULL,
    last_error_key text DEFAULT ''::text NOT NULL,
    last_error_reason_sealed text DEFAULT ''::text NOT NULL,
    last_error_at timestamp with time zone,
    last_error_notified_at timestamp with time zone,
    error_count integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: space_commands; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.space_commands (
    id bigint NOT NULL,
    session_id text NOT NULL,
    run_id bigint,
    action text NOT NULL,
    args jsonb DEFAULT '{}'::jsonb NOT NULL,
    expected_revision bigint NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    result jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone
);


--
-- Name: space_commands_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.space_commands_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: space_commands_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.space_commands_id_seq OWNED BY public.space_commands.id;


--
-- Name: space_friction_signals; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.space_friction_signals (
    id bigint NOT NULL,
    kind text DEFAULT 'nijika_idea'::text NOT NULL,
    module text DEFAULT ''::text NOT NULL,
    dedupe_key text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'open'::text NOT NULL,
    hits integer DEFAULT 1 NOT NULL,
    deliverable_id bigint,
    resolution_note_sealed text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: space_friction_signals_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.space_friction_signals_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: space_friction_signals_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.space_friction_signals_id_seq OWNED BY public.space_friction_signals.id;


--
-- Name: space_presence; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.space_presence (
    id integer NOT NULL,
    posture text DEFAULT 'desk'::text NOT NULL,
    lens text DEFAULT 'overview'::text NOT NULL,
    finance_track text DEFAULT 'personal'::text NOT NULL,
    cartridge text DEFAULT 'sunlit'::text NOT NULL,
    song jsonb DEFAULT '{}'::jsonb NOT NULL,
    focus_card jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT space_presence_id_check CHECK ((id = 1))
);


--
-- Name: space_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.space_sessions (
    id text NOT NULL,
    owner text NOT NULL,
    surface text NOT NULL,
    revision bigint DEFAULT 0 NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    snapshot jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT space_sessions_surface_check CHECK ((surface = ANY (ARRAY['gallery'::text, 'cinema'::text])))
);


--
-- Name: space_wallpaper; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.space_wallpaper (
    id smallint DEFAULT 1 NOT NULL,
    image bytea,
    content_type text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone,
    updated_by text DEFAULT ''::text NOT NULL,
    previous_image bytea,
    previous_content_type text DEFAULT ''::text NOT NULL,
    previous_updated_at timestamp with time zone,
    previous_updated_by text DEFAULT ''::text NOT NULL,
    blob_key text,
    previous_blob_key text,
    nbytes integer DEFAULT 0 NOT NULL,
    previous_nbytes integer DEFAULT 0 NOT NULL,
    CONSTRAINT space_wallpaper_singleton CHECK ((id = 1))
);


--
-- Name: speaker_aliases; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.speaker_aliases (
    alias_name text NOT NULL,
    person_id bigint,
    display_name text DEFAULT ''::text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: stage_cartridges; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stage_cartridges (
    slug text NOT NULL,
    name text NOT NULL,
    subtitle text DEFAULT ''::text NOT NULL,
    author text DEFAULT 'builtin'::text NOT NULL,
    tokens jsonb DEFAULT '{}'::jsonb NOT NULL,
    css_vars jsonb DEFAULT '{}'::jsonb NOT NULL,
    is_active boolean DEFAULT false NOT NULL,
    is_locked boolean DEFAULT false NOT NULL,
    previous_slug text DEFAULT 'sunlit'::text NOT NULL,
    reason_note text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: subscription_mail_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_mail_links (
    message_id text NOT NULL,
    subscription_id bigint NOT NULL,
    link_kind text DEFAULT 'notice'::text NOT NULL,
    scheduled_on date,
    amount numeric(14,2),
    currency text DEFAULT 'JPY'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT subscription_mail_links_link_kind_check CHECK ((link_kind = ANY (ARRAY['notice'::text, 'charge'::text])))
);


--
-- Name: subscription_mutes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_mutes (
    sub_key text NOT NULL,
    label text DEFAULT ''::text NOT NULL,
    reason text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: t3_activity_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.t3_activity_events (
    id bigint NOT NULL,
    environment_id text NOT NULL,
    environment_label text DEFAULT ''::text NOT NULL,
    thread_id text NOT NULL,
    project text DEFAULT ''::text NOT NULL,
    branch text DEFAULT ''::text NOT NULL,
    event_kind text NOT NULL,
    title_sealed text DEFAULT ''::text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: t3_activity_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.t3_activity_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: t3_activity_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.t3_activity_events_id_seq OWNED BY public.t3_activity_events.id;


--
-- Name: t3_threads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.t3_threads (
    environment_id text NOT NULL,
    thread_id text NOT NULL,
    environment_label text DEFAULT ''::text NOT NULL,
    project_id text DEFAULT ''::text NOT NULL,
    project text DEFAULT ''::text NOT NULL,
    project_title text DEFAULT ''::text NOT NULL,
    title_sealed text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'idle'::text NOT NULL,
    settled boolean DEFAULT false NOT NULL,
    archived boolean DEFAULT false NOT NULL,
    pinned boolean DEFAULT false NOT NULL,
    snoozed_until timestamp with time zone,
    branch text DEFAULT ''::text NOT NULL,
    worktree_path text DEFAULT ''::text NOT NULL,
    provider text DEFAULT ''::text NOT NULL,
    provider_label text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    is_dispatch boolean DEFAULT false NOT NULL,
    has_pending_request boolean DEFAULT false NOT NULL,
    has_actionable_plan boolean DEFAULT false NOT NULL,
    pending_request_sealed text DEFAULT ''::text NOT NULL,
    latest_message_sealed text DEFAULT ''::text NOT NULL,
    last_error_sealed text DEFAULT ''::text NOT NULL,
    pull_requests_json jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    last_run_completed_at timestamp with time zone,
    waiting_since timestamp with time zone,
    last_card_sig text DEFAULT ''::text NOT NULL,
    synced_at timestamp with time zone DEFAULT now() NOT NULL,
    latest_run_id text DEFAULT ''::text NOT NULL,
    active_run_id text DEFAULT ''::text NOT NULL,
    local_optimistic boolean DEFAULT false NOT NULL,
    device_observed_at timestamp with time zone
);


--
-- Name: task_approval_denials; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_approval_denials (
    id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer DEFAULT 0 NOT NULL,
    fingerprint text NOT NULL,
    item_id bigint,
    denied_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: task_approval_denials_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_approval_denials_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_approval_denials_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_approval_denials_id_seq OWNED BY public.task_approval_denials.id;


--
-- Name: task_approval_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_approval_grants (
    id bigint NOT NULL,
    fingerprint text NOT NULL,
    action_type text DEFAULT ''::text NOT NULL,
    scope_label text DEFAULT ''::text NOT NULL,
    granted_by text DEFAULT 'owner'::text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: task_approval_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_approval_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_approval_grants_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_approval_grants_id_seq OWNED BY public.task_approval_grants.id;


--
-- Name: task_approval_resumes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_approval_resumes (
    id bigint NOT NULL,
    approval_item_id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    origin_generation integer NOT NULL,
    origin_message_id bigint,
    decision text NOT NULL,
    item_title_sealed text DEFAULT ''::text NOT NULL,
    resume_idempotency_key text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    claim_owner text DEFAULT ''::text NOT NULL,
    lease_until timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    started_message_id bigint,
    started_run_id bigint,
    started_inbox_id bigint,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    CONSTRAINT chk_task_approval_resumes_decision CHECK ((decision = ANY (ARRAY['accept'::text, 'reject'::text])))
);


--
-- Name: task_approval_resumes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_approval_resumes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_approval_resumes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_approval_resumes_id_seq OWNED BY public.task_approval_resumes.id;


--
-- Name: task_artifact_evidence; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_artifact_evidence (
    id bigint NOT NULL,
    artifact_uid text NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer DEFAULT 0 NOT NULL,
    run_id bigint,
    tool_call_id text DEFAULT ''::text NOT NULL,
    kind text NOT NULL,
    provenance text DEFAULT 'verified_server'::text NOT NULL,
    verification_level text DEFAULT 'unverified'::text NOT NULL,
    delivery_state text DEFAULT 'candidate'::text NOT NULL,
    status text DEFAULT 'ready'::text NOT NULL,
    source_ref text DEFAULT ''::text NOT NULL,
    title_sealed text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    meta_sealed text DEFAULT ''::text NOT NULL,
    url text DEFAULT ''::text NOT NULL,
    content_bytes integer DEFAULT 0 NOT NULL,
    truncated boolean DEFAULT false NOT NULL,
    schema_version integer DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: task_artifact_evidence_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_artifact_evidence_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_artifact_evidence_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_artifact_evidence_id_seq OWNED BY public.task_artifact_evidence.id;


--
-- Name: task_event_triggers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_event_triggers (
    id bigint NOT NULL,
    event_fingerprint text NOT NULL,
    trigger_kind text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    source_ref text DEFAULT ''::text NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    task_thread_id bigint,
    start_idempotency_key text NOT NULL,
    reservation_id text DEFAULT ''::text NOT NULL,
    admitted_at timestamp with time zone,
    quota_day_jst text DEFAULT ''::text NOT NULL,
    started_message_id bigint,
    started_run_id bigint,
    started_inbox_id bigint,
    claimed_by text DEFAULT ''::text NOT NULL,
    lease_until timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    revision integer DEFAULT 1 NOT NULL
);


--
-- Name: task_event_triggers_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_event_triggers_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_event_triggers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_event_triggers_id_seq OWNED BY public.task_event_triggers.id;


--
-- Name: task_executions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_executions (
    id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer DEFAULT 0 NOT NULL,
    environment_id text DEFAULT 'kettu-studio'::text NOT NULL,
    launch_source text DEFAULT 'mcp_t3_starts'::text NOT NULL,
    source_inbox_id bigint,
    source_run_id bigint,
    launch_request_id text NOT NULL,
    workshop_root_id text DEFAULT ''::text NOT NULL,
    workshop_thread_id text DEFAULT ''::text NOT NULL,
    workshop_run_id text DEFAULT ''::text NOT NULL,
    execution_kind text DEFAULT 'kettu_direct'::text NOT NULL,
    execution_status text DEFAULT 'starting'::text NOT NULL,
    required_for_completion boolean DEFAULT true NOT NULL,
    stop_requested_at timestamp with time zone,
    last_observed_at timestamp with time zone DEFAULT now() NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    revision integer DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    effective_generation integer,
    stop_attempts integer DEFAULT 0 NOT NULL,
    last_stop_attempt_at timestamp with time zone,
    next_stop_retry_at timestamp with time zone,
    superseded_by_execution_id bigint,
    target_key text DEFAULT ''::text NOT NULL,
    claimed_requests jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: task_executions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_executions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_executions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_executions_id_seq OWNED BY public.task_executions.id;


--
-- Name: task_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_receipts (
    id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer DEFAULT 0 NOT NULL,
    receipt_kind text NOT NULL,
    main_thread_id bigint,
    parent_message_id bigint,
    summary_sealed text DEFAULT ''::text NOT NULL,
    deliverables_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT task_receipts_receipt_kind_check CHECK ((receipt_kind = ANY (ARRAY['done'::text, 'failed'::text, 'stopped'::text, 'waiting_user'::text, 'stalled'::text])))
);


--
-- Name: task_receipts_dedup_archive; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_receipts_dedup_archive (
    archived_at timestamp with time zone DEFAULT now() NOT NULL,
    original_id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer NOT NULL,
    receipt_kind text NOT NULL,
    summary_sealed text DEFAULT ''::text NOT NULL,
    deliverables_count integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone,
    archived_reason text DEFAULT 'migration_248_terminal_dedup'::text NOT NULL
);


--
-- Name: task_receipts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_receipts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_receipts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_receipts_id_seq OWNED BY public.task_receipts.id;


--
-- Name: task_tool_journal; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_tool_journal (
    id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer DEFAULT 0 NOT NULL,
    tool_call_id text NOT NULL,
    tool_name text NOT NULL,
    args_fingerprint text NOT NULL,
    status text DEFAULT 'started'::text NOT NULL,
    result_sealed text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT task_tool_journal_status_check CHECK ((status = ANY (ARRAY['started'::text, 'completed'::text, 'unknown'::text])))
);


--
-- Name: task_tool_journal_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_tool_journal_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_tool_journal_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_tool_journal_id_seq OWNED BY public.task_tool_journal.id;


--
-- Name: task_turns; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_turns (
    id bigint NOT NULL,
    task_thread_id bigint NOT NULL,
    task_generation integer NOT NULL,
    assistant_message_id bigint NOT NULL,
    run_id bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: task_turns_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.task_turns_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: task_turns_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.task_turns_id_seq OWNED BY public.task_turns.id;


--
-- Name: together_talks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.together_talks (
    id bigint NOT NULL,
    started_by text NOT NULL,
    state text DEFAULT 'done'::text NOT NULL,
    external_id text,
    lines text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT together_talks_started_by_check CHECK ((started_by = ANY (ARRAY['alice'::text, 'nijika'::text]))),
    CONSTRAINT together_talks_state_check CHECK ((state = ANY (ARRAY['waiting'::text, 'taken'::text, 'done'::text])))
);


--
-- Name: together_talks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.together_talks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: together_talks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.together_talks_id_seq OWNED BY public.together_talks.id;


--
-- Name: told; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.told (
    key text NOT NULL,
    card bigint,
    at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: transactions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.transactions (
    id bigint NOT NULL,
    account_id bigint,
    on_date date DEFAULT CURRENT_DATE NOT NULL,
    direction text DEFAULT '支出'::text NOT NULL,
    amount numeric NOT NULL,
    currency text DEFAULT 'JPY'::text NOT NULL,
    category text DEFAULT '其他'::text NOT NULL,
    merchant text DEFAULT ''::text NOT NULL,
    owner text DEFAULT '个人'::text NOT NULL,
    ext_id text DEFAULT ''::text NOT NULL,
    note text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    source text DEFAULT 'web'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    dup_of bigint,
    not_dup boolean DEFAULT false NOT NULL,
    person_id bigint,
    book text NOT NULL,
    book_by text DEFAULT 'pending'::text NOT NULL,
    void_reason text DEFAULT ''::text NOT NULL,
    occurred_at timestamp with time zone,
    CONSTRAINT transactions_amount_check CHECK ((amount >= (0)::numeric)),
    CONSTRAINT transactions_book_by_check CHECK ((book_by = ANY (ARRAY['manual'::text, 'rule'::text, 'guess'::text, 'pending'::text]))),
    CONSTRAINT transactions_book_check CHECK ((book = ANY (ARRAY['个人收支'::text, '代购'::text, '合伙卡牌'::text, '自营生意'::text]))),
    CONSTRAINT transactions_category_check CHECK ((category = ANY (ARRAY['餐饮'::text, '日用'::text, '交通'::text, '住房'::text, '通讯订阅'::text, '数码'::text, '医疗'::text, '学业科研'::text, '娱乐'::text, '人情'::text, '公司经营'::text, '收入'::text, '转账'::text, '其他'::text]))),
    CONSTRAINT transactions_currency_check CHECK ((currency = ANY (ARRAY['JPY'::text, 'CNY'::text, 'USD'::text, 'EUR'::text, 'HKD'::text]))),
    CONSTRAINT transactions_direction_check CHECK ((direction = ANY (ARRAY['支出'::text, '收入'::text, '转账'::text]))),
    CONSTRAINT transactions_dup_of_self CHECK (((dup_of IS NULL) OR (dup_of <> id))),
    CONSTRAINT transactions_merchant_check CHECK ((char_length(merchant) <= 160)),
    CONSTRAINT transactions_owner_check CHECK ((owner = ANY (ARRAY['个人'::text, '公司'::text]))),
    CONSTRAINT transactions_void_reason_check CHECK ((char_length(void_reason) <= 200))
);


--
-- Name: transactions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.transactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: transactions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.transactions_id_seq OWNED BY public.transactions.id;


--
-- Name: transit_taps; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.transit_taps (
    id bigint NOT NULL,
    tapped_at timestamp with time zone NOT NULL,
    card text DEFAULT ''::text NOT NULL,
    merchant text DEFAULT ''::text NOT NULL,
    amount numeric DEFAULT 0 NOT NULL,
    station_name text DEFAULT ''::text NOT NULL,
    payload_sealed text DEFAULT ''::text NOT NULL,
    ext_id text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: transit_taps_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.transit_taps_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: transit_taps_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.transit_taps_id_seq OWNED BY public.transit_taps.id;


--
-- Name: viewer_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.viewer_sessions (
    id bigint NOT NULL,
    name text NOT NULL,
    token_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone
);


--
-- Name: viewer_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.viewer_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: viewer_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.viewer_sessions_id_seq OWNED BY public.viewer_sessions.id;


--
-- Name: voice_asr_failures; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_asr_failures (
    drive_file_id text NOT NULL,
    attempts integer DEFAULT 1 NOT NULL,
    last_error text DEFAULT ''::text NOT NULL,
    retry_after timestamp with time zone NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: voice_asr_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_asr_jobs (
    chunk_id text NOT NULL,
    source text NOT NULL,
    device text DEFAULT '箱庭手机'::text NOT NULL,
    day_str text DEFAULT ''::text NOT NULL,
    filename text DEFAULT ''::text NOT NULL,
    drive_file_id text DEFAULT ''::text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone NOT NULL,
    flagged boolean DEFAULT false NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    asr_job_id text DEFAULT ''::text NOT NULL,
    submitted_at timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    retry_after timestamp with time zone,
    last_error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT voice_asr_jobs_source_check CHECK ((source = ANY (ARRAY['spool'::text, 'gdrive'::text]))),
    CONSTRAINT voice_asr_jobs_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'submitted'::text, 'done'::text, 'deduped'::text, 'unreadable'::text, 'failed'::text])))
);


--
-- Name: voice_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_chunks (
    chunk_id text NOT NULL,
    status text NOT NULL,
    drive_file_id text DEFAULT ''::text NOT NULL,
    model text DEFAULT ''::text NOT NULL,
    sentences integer DEFAULT 0 NOT NULL,
    audio_seconds real DEFAULT 0 NOT NULL,
    error text DEFAULT ''::text NOT NULL,
    processed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT voice_chunks_status_check CHECK ((status = ANY (ARRAY['done'::text, 'missing'::text, 'error'::text, 'unreadable'::text])))
);


--
-- Name: voice_embeddings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_embeddings (
    chunk_id text NOT NULL,
    seq integer NOT NULL,
    dur real NOT NULL,
    speech_ratio real DEFAULT 0 NOT NULL,
    vec text DEFAULT ''::text NOT NULL
);


--
-- Name: voice_marks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voice_marks (
    chunk_id text NOT NULL,
    seq integer NOT NULL,
    kind text NOT NULL,
    score real DEFAULT 0 NOT NULL,
    voiceprint_id bigint,
    slot integer DEFAULT 0 NOT NULL,
    rule_version integer DEFAULT 0 NOT NULL,
    decided_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT voice_marks_kind_check CHECK ((kind = ANY (ARRAY['self'::text, 'nonspeech'::text, 'other'::text])))
);


--
-- Name: voiceprints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.voiceprints (
    id bigint NOT NULL,
    kind text NOT NULL,
    person_id bigint,
    label text DEFAULT ''::text NOT NULL,
    scene text DEFAULT ''::text NOT NULL,
    model text NOT NULL,
    vec text NOT NULL,
    sample_seconds real DEFAULT 0 NOT NULL,
    source text DEFAULT ''::text NOT NULL,
    created_by text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    reviewed_at timestamp with time zone,
    reviewed_by text DEFAULT ''::text NOT NULL,
    CONSTRAINT voiceprints_kind_check CHECK ((kind = ANY (ARRAY['self'::text, 'person'::text, 'unknown'::text, 'nonspeech'::text])))
);


--
-- Name: voiceprints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.voiceprints_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: voiceprints_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.voiceprints_id_seq OWNED BY public.voiceprints.id;


--
-- Name: watch_bookmarks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.watch_bookmarks (
    id text NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    local_day date NOT NULL,
    segment_client_id text DEFAULT ''::text NOT NULL,
    offset_sec real DEFAULT 0.0 NOT NULL,
    clip_transcript_sealed text DEFAULT ''::text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: watch_fingerprints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.watch_fingerprints (
    key text NOT NULL,
    fingerprint text NOT NULL,
    unchanged_streak integer DEFAULT 0 NOT NULL,
    meta jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_checked_at timestamp with time zone DEFAULT now() NOT NULL,
    last_changed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: watch_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.watch_state (
    key text NOT NULL,
    fails integer DEFAULT 0 NOT NULL,
    since timestamp with time zone,
    card_id bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: wechat_chats; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.wechat_chats (
    talker_id text NOT NULL,
    chat_type text NOT NULL,
    display_name text NOT NULL,
    remark text DEFAULT ''::text NOT NULL,
    person_id integer,
    message_count integer DEFAULT 0 NOT NULL,
    session_count integer DEFAULT 0 NOT NULL,
    first_at timestamp with time zone,
    last_at timestamp with time zone,
    import_batch text DEFAULT 'wechat'::text NOT NULL,
    imported_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT wechat_chats_chat_type_check CHECK ((chat_type = ANY (ARRAY['dm'::text, 'group'::text])))
);


--
-- Name: wechat_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.wechat_sessions (
    id bigint NOT NULL,
    session_key text NOT NULL,
    talker_id text NOT NULL,
    on_date date NOT NULL,
    started_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone NOT NULL,
    msg_count integer DEFAULT 0 NOT NULL,
    my_msg_count integer DEFAULT 0 NOT NULL,
    speakers text DEFAULT ''::text NOT NULL,
    transcript text NOT NULL,
    content_sha256 text NOT NULL,
    import_batch text DEFAULT 'wechat'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: wechat_sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.wechat_sessions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: wechat_sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.wechat_sessions_id_seq OWNED BY public.wechat_sessions.id;


--
-- Name: wishes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.wishes (
    id bigint NOT NULL,
    slug text NOT NULL,
    kind text DEFAULT 'wish'::text NOT NULL,
    title text NOT NULL,
    query_hint text DEFAULT ''::text NOT NULL,
    target_price numeric(12,2),
    currency text DEFAULT 'JPY'::text NOT NULL,
    status text DEFAULT 'watching'::text NOT NULL,
    note_sealed text DEFAULT ''::text NOT NULL,
    hit_summary text DEFAULT ''::text NOT NULL,
    evidence_refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    last_checked_at timestamp with time zone,
    hit_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_attempt_at timestamp with time zone,
    last_check_status text,
    last_observed_price numeric(12,2),
    last_observed_currency text,
    CONSTRAINT wishes_kind_check CHECK ((kind = ANY (ARRAY['wish'::text, 'radar'::text, 'trip'::text, 'release'::text, 'gift'::text, 'gear'::text]))),
    CONSTRAINT wishes_status_check CHECK ((status = ANY (ARRAY['watching'::text, 'hit'::text, 'fulfilled'::text, 'paused'::text, 'archived'::text])))
);


--
-- Name: wishes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.wishes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: wishes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.wishes_id_seq OWNED BY public.wishes.id;


--
-- Name: workshop_artifact_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workshop_artifact_versions (
    id bigint NOT NULL,
    artifact_id bigint NOT NULL,
    version integer NOT NULL,
    blob_key text NOT NULL,
    mime text NOT NULL,
    size bigint NOT NULL,
    sha256 text NOT NULL,
    note_sealed text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT workshop_artifact_versions_size_check CHECK ((size >= 0)),
    CONSTRAINT workshop_artifact_versions_version_check CHECK ((version >= 1))
);


--
-- Name: workshop_artifact_versions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workshop_artifact_versions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: workshop_artifact_versions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workshop_artifact_versions_id_seq OWNED BY public.workshop_artifact_versions.id;


--
-- Name: workshop_artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workshop_artifacts (
    id bigint NOT NULL,
    slug text NOT NULL,
    title_sealed text NOT NULL,
    kind text NOT NULL,
    project text DEFAULT ''::text NOT NULL,
    thread_id text DEFAULT ''::text NOT NULL,
    environment_id text DEFAULT ''::text NOT NULL,
    created_by text NOT NULL,
    latest_version integer DEFAULT 0 NOT NULL,
    archived_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT workshop_artifacts_kind_check CHECK ((kind = ANY (ARRAY['html'::text, 'svg'::text, 'image'::text, 'markdown'::text, 'text'::text, 'pdf'::text])))
);


--
-- Name: workshop_artifacts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.workshop_artifacts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: workshop_artifacts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.workshop_artifacts_id_seq OWNED BY public.workshop_artifacts.id;


--
-- Name: workshop_start_receipts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.workshop_start_receipts (
    request_id text NOT NULL,
    fingerprint text NOT NULL,
    state text NOT NULL,
    environment text NOT NULL,
    project text NOT NULL,
    title text DEFAULT ''::text NOT NULL,
    rpc_id text DEFAULT ''::text NOT NULL,
    thread_id text DEFAULT ''::text NOT NULL,
    returned_project text DEFAULT ''::text NOT NULL,
    result_json jsonb,
    error text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT workshop_start_receipts_state_check CHECK ((state = ANY (ARRAY['in_flight'::text, 'started'::text, 'unknown'::text, 'quarantined'::text, 'rejected'::text])))
);


--
-- Name: accounts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.accounts ALTER COLUMN id SET DEFAULT nextval('public.accounts_id_seq'::regclass);


--
-- Name: api_keys id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys ALTER COLUMN id SET DEFAULT nextval('public.api_keys_id_seq'::regclass);


--
-- Name: atelier_images id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_images ALTER COLUMN id SET DEFAULT nextval('public.atelier_images_id_seq'::regclass);


--
-- Name: atelier_jobs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_jobs ALTER COLUMN id SET DEFAULT nextval('public.atelier_jobs_id_seq'::regclass);


--
-- Name: atelier_materials id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_materials ALTER COLUMN id SET DEFAULT nextval('public.atelier_materials_id_seq'::regclass);


--
-- Name: atelier_versions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_versions ALTER COLUMN id SET DEFAULT nextval('public.atelier_versions_id_seq'::regclass);


--
-- Name: atelier_works id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_works ALTER COLUMN id SET DEFAULT nextval('public.atelier_works_id_seq'::regclass);


--
-- Name: attention_rules id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.attention_rules ALTER COLUMN id SET DEFAULT nextval('public.attention_rules_id_seq'::regclass);


--
-- Name: audit_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log ALTER COLUMN id SET DEFAULT nextval('public.audit_log_id_seq'::regclass);


--
-- Name: backfill_docs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.backfill_docs ALTER COLUMN id SET DEFAULT nextval('public.backfill_docs_id_seq'::regclass);


--
-- Name: balance_snapshots id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.balance_snapshots ALTER COLUMN id SET DEFAULT nextval('public.balance_snapshots_id_seq'::regclass);


--
-- Name: book_bookmarks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_bookmarks ALTER COLUMN id SET DEFAULT nextval('public.book_bookmarks_id_seq'::regclass);


--
-- Name: book_compile_jobs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_compile_jobs ALTER COLUMN id SET DEFAULT nextval('public.book_compile_jobs_id_seq'::regclass);


--
-- Name: book_downloads id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_downloads ALTER COLUMN id SET DEFAULT nextval('public.book_downloads_id_seq'::regclass);


--
-- Name: book_highlights id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_highlights ALTER COLUMN id SET DEFAULT nextval('public.book_highlights_id_seq'::regclass);


--
-- Name: book_reading_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_reading_sessions ALTER COLUMN id SET DEFAULT nextval('public.book_reading_sessions_id_seq'::regclass);


--
-- Name: briefs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.briefs ALTER COLUMN id SET DEFAULT nextval('public.briefs_id_seq'::regclass);


--
-- Name: budgets id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.budgets ALTER COLUMN id SET DEFAULT nextval('public.budgets_id_seq'::regclass);


--
-- Name: butler_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_items ALTER COLUMN id SET DEFAULT nextval('public.butler_items_id_seq'::regclass);


--
-- Name: butler_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_runs ALTER COLUMN id SET DEFAULT nextval('public.butler_runs_id_seq'::regclass);


--
-- Name: charges id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.charges ALTER COLUMN id SET DEFAULT nextval('public.charges_id_seq'::regclass);


--
-- Name: chat_messages id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages ALTER COLUMN id SET DEFAULT nextval('public.chat_messages_id_seq'::regclass);


--
-- Name: chat_threads id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads ALTER COLUMN id SET DEFAULT nextval('public.chat_threads_id_seq'::regclass);


--
-- Name: cinema_media_jobs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_media_jobs ALTER COLUMN id SET DEFAULT nextval('public.cinema_media_jobs_id_seq'::regclass);


--
-- Name: cinema_subscriptions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_subscriptions ALTER COLUMN id SET DEFAULT nextval('public.cinema_subscriptions_id_seq'::regclass);


--
-- Name: cinema_watches id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_watches ALTER COLUMN id SET DEFAULT nextval('public.cinema_watches_id_seq'::regclass);


--
-- Name: cognitive_concepts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_concepts ALTER COLUMN id SET DEFAULT nextval('public.cognitive_concepts_id_seq'::regclass);


--
-- Name: cognitive_grammar_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_grammar_items ALTER COLUMN id SET DEFAULT nextval('public.cognitive_grammar_items_id_seq'::regclass);


--
-- Name: cognitive_lexicon_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_lexicon_items ALTER COLUMN id SET DEFAULT nextval('public.cognitive_lexicon_items_id_seq'::regclass);


--
-- Name: cognitive_observations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_observations ALTER COLUMN id SET DEFAULT nextval('public.cognitive_observations_id_seq'::regclass);


--
-- Name: collab_letters id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.collab_letters ALTER COLUMN id SET DEFAULT nextval('public.collab_letters_id_seq'::regclass);


--
-- Name: concerns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.concerns ALTER COLUMN id SET DEFAULT nextval('public.concerns_id_seq'::regclass);


--
-- Name: conclusions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conclusions ALTER COLUMN id SET DEFAULT nextval('public.conclusions_id_seq'::regclass);


--
-- Name: day_recordings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.day_recordings ALTER COLUMN id SET DEFAULT nextval('public.day_recordings_id_seq'::regclass);


--
-- Name: desk_card_marks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.desk_card_marks ALTER COLUMN id SET DEFAULT nextval('public.desk_card_marks_id_seq'::regclass);


--
-- Name: dev_deliverables id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dev_deliverables ALTER COLUMN id SET DEFAULT nextval('public.dev_deliverables_id_seq'::regclass);


--
-- Name: devices id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.devices ALTER COLUMN id SET DEFAULT nextval('public.devices_id_seq'::regclass);


--
-- Name: document_recognition_attempts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_recognition_attempts ALTER COLUMN id SET DEFAULT nextval('public.document_recognition_attempts_id_seq'::regclass);


--
-- Name: documents id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents ALTER COLUMN id SET DEFAULT nextval('public.documents_id_seq'::regclass);


--
-- Name: dossiers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dossiers ALTER COLUMN id SET DEFAULT nextval('public.dossiers_id_seq'::regclass);


--
-- Name: energy_anchors id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.energy_anchors ALTER COLUMN id SET DEFAULT nextval('public.energy_anchors_id_seq'::regclass);


--
-- Name: escrow_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.escrow_orders ALTER COLUMN id SET DEFAULT nextval('public.escrow_orders_id_seq'::regclass);


--
-- Name: events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.events ALTER COLUMN id SET DEFAULT nextval('public.events_id_seq'::regclass);


--
-- Name: excerpts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.excerpts ALTER COLUMN id SET DEFAULT nextval('public.excerpts_id_seq'::regclass);


--
-- Name: fanear_deliveries id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_deliveries ALTER COLUMN id SET DEFAULT nextval('public.fanear_deliveries_id_seq'::regclass);


--
-- Name: fanear_notes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_notes ALTER COLUMN id SET DEFAULT nextval('public.fanear_notes_id_seq'::regclass);


--
-- Name: gallery_media id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gallery_media ALTER COLUMN id SET DEFAULT nextval('public.gallery_media_id_seq'::regclass);


--
-- Name: goal_logs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_logs ALTER COLUMN id SET DEFAULT nextval('public.goal_logs_id_seq'::regclass);


--
-- Name: goal_steps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_steps ALTER COLUMN id SET DEFAULT nextval('public.goal_steps_id_seq'::regclass);


--
-- Name: goals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goals ALTER COLUMN id SET DEFAULT nextval('public.goals_id_seq'::regclass);


--
-- Name: gps_points id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gps_points ALTER COLUMN id SET DEFAULT nextval('public.gps_points_id_seq'::regclass);


--
-- Name: growth_pairs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_pairs ALTER COLUMN id SET DEFAULT nextval('public.growth_pairs_id_seq'::regclass);


--
-- Name: growth_proposals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_proposals ALTER COLUMN id SET DEFAULT nextval('public.growth_proposals_id_seq'::regclass);


--
-- Name: hand_reports id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_reports ALTER COLUMN id SET DEFAULT nextval('public.hand_reports_id_seq'::regclass);


--
-- Name: hand_run_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_run_events ALTER COLUMN id SET DEFAULT nextval('public.hand_run_events_id_seq'::regclass);


--
-- Name: health_metrics id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_metrics ALTER COLUMN id SET DEFAULT nextval('public.health_metrics_id_seq'::regclass);


--
-- Name: health_records id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_records ALTER COLUMN id SET DEFAULT nextval('public.health_records_id_seq'::regclass);


--
-- Name: health_samples id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_samples ALTER COLUMN id SET DEFAULT nextval('public.health_samples_id_seq'::regclass);


--
-- Name: heart_beats id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.heart_beats ALTER COLUMN id SET DEFAULT nextval('public.heart_beats_id_seq'::regclass);


--
-- Name: heart_senses id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.heart_senses ALTER COLUMN id SET DEFAULT nextval('public.heart_senses_id_seq'::regclass);


--
-- Name: her_reach_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.her_reach_log ALTER COLUMN id SET DEFAULT nextval('public.her_reach_log_id_seq'::regclass);


--
-- Name: interactions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.interactions ALTER COLUMN id SET DEFAULT nextval('public.interactions_id_seq'::regclass);


--
-- Name: inventory id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inventory ALTER COLUMN id SET DEFAULT nextval('public.inventory_id_seq'::regclass);


--
-- Name: invites id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invites ALTER COLUMN id SET DEFAULT nextval('public.invites_id_seq'::regclass);


--
-- Name: journal id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal ALTER COLUMN id SET DEFAULT nextval('public.journal_id_seq'::regclass);


--
-- Name: lesson_log id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_log ALTER COLUMN id SET DEFAULT nextval('public.lesson_log_id_seq'::regclass);


--
-- Name: lesson_outcomes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_outcomes ALTER COLUMN id SET DEFAULT nextval('public.lesson_outcomes_id_seq'::regclass);


--
-- Name: life_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_events ALTER COLUMN id SET DEFAULT nextval('public.life_events_id_seq'::regclass);


--
-- Name: machine_samples id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.machine_samples ALTER COLUMN id SET DEFAULT nextval('public.machine_samples_id_seq'::regclass);


--
-- Name: mail_outbox id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_outbox ALTER COLUMN id SET DEFAULT nextval('public.mail_outbox_id_seq'::regclass);


--
-- Name: mail_sender_routes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_sender_routes ALTER COLUMN id SET DEFAULT nextval('public.mail_sender_routes_id_seq'::regclass);


--
-- Name: manual_subscriptions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.manual_subscriptions ALTER COLUMN id SET DEFAULT nextval('public.manual_subscriptions_id_seq'::regclass);


--
-- Name: mission_slices id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices ALTER COLUMN id SET DEFAULT nextval('public.mission_slices_id_seq'::regclass);


--
-- Name: model_calls id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_calls ALTER COLUMN id SET DEFAULT nextval('public.model_calls_id_seq'::regclass);


--
-- Name: music_art_stories id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_stories ALTER COLUMN id SET DEFAULT nextval('public.music_art_stories_id_seq'::regclass);


--
-- Name: music_art_story_scenes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes ALTER COLUMN id SET DEFAULT nextval('public.music_art_story_scenes_id_seq'::regclass);


--
-- Name: music_brought id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_brought ALTER COLUMN id SET DEFAULT nextval('public.music_brought_id_seq'::regclass);


--
-- Name: music_commands id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_commands ALTER COLUMN id SET DEFAULT nextval('public.music_commands_id_seq'::regclass);


--
-- Name: music_playlist_waits id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_playlist_waits ALTER COLUMN id SET DEFAULT nextval('public.music_playlist_waits_id_seq'::regclass);


--
-- Name: music_plays id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_plays ALTER COLUMN id SET DEFAULT nextval('public.music_plays_id_seq'::regclass);


--
-- Name: music_rec_picks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_rec_picks ALTER COLUMN id SET DEFAULT nextval('public.music_rec_picks_id_seq'::regclass);


--
-- Name: music_song_notes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_notes ALTER COLUMN id SET DEFAULT nextval('public.music_song_notes_id_seq'::regclass);


--
-- Name: nijika_drawings id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_drawings ALTER COLUMN id SET DEFAULT nextval('public.nijika_drawings_id_seq'::regclass);


--
-- Name: nijika_inbox id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inbox ALTER COLUMN id SET DEFAULT nextval('public.nijika_inbox_id_seq'::regclass);


--
-- Name: nijika_inner id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inner ALTER COLUMN id SET DEFAULT nextval('public.nijika_inner_id_seq'::regclass);


--
-- Name: nijika_offers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_offers ALTER COLUMN id SET DEFAULT nextval('public.nijika_offers_id_seq'::regclass);


--
-- Name: passkeys id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.passkeys ALTER COLUMN id SET DEFAULT nextval('public.passkeys_id_seq'::regclass);


--
-- Name: people id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.people ALTER COLUMN id SET DEFAULT nextval('public.people_id_seq'::regclass);


--
-- Name: person_contacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.person_contacts ALTER COLUMN id SET DEFAULT nextval('public.person_contacts_id_seq'::regclass);


--
-- Name: personal_resources id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_resources ALTER COLUMN id SET DEFAULT nextval('public.personal_resources_id_seq'::regclass);


--
-- Name: place_visits id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.place_visits ALTER COLUMN id SET DEFAULT nextval('public.place_visits_id_seq'::regclass);


--
-- Name: portrait_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portrait_items ALTER COLUMN id SET DEFAULT nextval('public.portrait_items_id_seq'::regclass);


--
-- Name: private_ai_letters id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters ALTER COLUMN id SET DEFAULT nextval('public.private_ai_letters_id_seq'::regclass);


--
-- Name: proactivity_reach_decisions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proactivity_reach_decisions ALTER COLUMN id SET DEFAULT nextval('public.proactivity_reach_decisions_id_seq'::regclass);


--
-- Name: promises id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promises ALTER COLUMN id SET DEFAULT nextval('public.promises_id_seq'::regclass);


--
-- Name: push_subscriptions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_subscriptions ALTER COLUMN id SET DEFAULT nextval('public.push_subscriptions_id_seq'::regclass);


--
-- Name: quotas id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.quotas ALTER COLUMN id SET DEFAULT nextval('public.quotas_id_seq'::regclass);


--
-- Name: recording_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recording_sessions ALTER COLUMN id SET DEFAULT nextval('public.recording_sessions_id_seq'::regclass);


--
-- Name: relayed_consent_uses id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consent_uses ALTER COLUMN id SET DEFAULT nextval('public.relayed_consent_uses_id_seq'::regclass);


--
-- Name: relayed_consents id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consents ALTER COLUMN id SET DEFAULT nextval('public.relayed_consents_id_seq'::regclass);


--
-- Name: review_analysis_items id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_analysis_items ALTER COLUMN id SET DEFAULT nextval('public.review_analysis_items_id_seq'::regclass);


--
-- Name: review_runs id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_runs ALTER COLUMN id SET DEFAULT nextval('public.review_runs_id_seq'::regclass);


--
-- Name: routines id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routines ALTER COLUMN id SET DEFAULT nextval('public.routines_id_seq'::regclass);


--
-- Name: row_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.row_history ALTER COLUMN id SET DEFAULT nextval('public.row_history_id_seq'::regclass);


--
-- Name: sanctuary_creations id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_creations ALTER COLUMN id SET DEFAULT nextval('public.sanctuary_creations_id_seq'::regclass);


--
-- Name: sanctuary_versions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_versions ALTER COLUMN id SET DEFAULT nextval('public.sanctuary_versions_id_seq'::regclass);


--
-- Name: shield_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shield_events ALTER COLUMN id SET DEFAULT nextval('public.shield_events_id_seq'::regclass);


--
-- Name: shop_orders id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shop_orders ALTER COLUMN id SET DEFAULT nextval('public.shop_orders_id_seq'::regclass);


--
-- Name: space_commands id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_commands ALTER COLUMN id SET DEFAULT nextval('public.space_commands_id_seq'::regclass);


--
-- Name: space_friction_signals id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_friction_signals ALTER COLUMN id SET DEFAULT nextval('public.space_friction_signals_id_seq'::regclass);


--
-- Name: t3_activity_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.t3_activity_events ALTER COLUMN id SET DEFAULT nextval('public.t3_activity_events_id_seq'::regclass);


--
-- Name: task_approval_denials id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_denials ALTER COLUMN id SET DEFAULT nextval('public.task_approval_denials_id_seq'::regclass);


--
-- Name: task_approval_grants id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_grants ALTER COLUMN id SET DEFAULT nextval('public.task_approval_grants_id_seq'::regclass);


--
-- Name: task_approval_resumes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_resumes ALTER COLUMN id SET DEFAULT nextval('public.task_approval_resumes_id_seq'::regclass);


--
-- Name: task_artifact_evidence id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_artifact_evidence ALTER COLUMN id SET DEFAULT nextval('public.task_artifact_evidence_id_seq'::regclass);


--
-- Name: task_event_triggers id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_event_triggers ALTER COLUMN id SET DEFAULT nextval('public.task_event_triggers_id_seq'::regclass);


--
-- Name: task_executions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_executions ALTER COLUMN id SET DEFAULT nextval('public.task_executions_id_seq'::regclass);


--
-- Name: task_receipts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts ALTER COLUMN id SET DEFAULT nextval('public.task_receipts_id_seq'::regclass);


--
-- Name: task_tool_journal id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_tool_journal ALTER COLUMN id SET DEFAULT nextval('public.task_tool_journal_id_seq'::regclass);


--
-- Name: task_turns id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_turns ALTER COLUMN id SET DEFAULT nextval('public.task_turns_id_seq'::regclass);


--
-- Name: together_talks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.together_talks ALTER COLUMN id SET DEFAULT nextval('public.together_talks_id_seq'::regclass);


--
-- Name: transactions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transactions ALTER COLUMN id SET DEFAULT nextval('public.transactions_id_seq'::regclass);


--
-- Name: transit_taps id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transit_taps ALTER COLUMN id SET DEFAULT nextval('public.transit_taps_id_seq'::regclass);


--
-- Name: viewer_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.viewer_sessions ALTER COLUMN id SET DEFAULT nextval('public.viewer_sessions_id_seq'::regclass);


--
-- Name: voiceprints id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voiceprints ALTER COLUMN id SET DEFAULT nextval('public.voiceprints_id_seq'::regclass);


--
-- Name: wechat_sessions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_sessions ALTER COLUMN id SET DEFAULT nextval('public.wechat_sessions_id_seq'::regclass);


--
-- Name: wishes id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wishes ALTER COLUMN id SET DEFAULT nextval('public.wishes_id_seq'::regclass);


--
-- Name: workshop_artifact_versions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifact_versions ALTER COLUMN id SET DEFAULT nextval('public.workshop_artifact_versions_id_seq'::regclass);


--
-- Name: workshop_artifacts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifacts ALTER COLUMN id SET DEFAULT nextval('public.workshop_artifacts_id_seq'::regclass);


--
-- Name: accounts accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT accounts_pkey PRIMARY KEY (id);


--
-- Name: adhd_sessions adhd_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.adhd_sessions
    ADD CONSTRAINT adhd_sessions_pkey PRIMARY KEY (id);


--
-- Name: ai_resource_reviews ai_resource_reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_resource_reviews
    ADD CONSTRAINT ai_resource_reviews_pkey PRIMARY KEY (session_id);


--
-- Name: api_keys api_keys_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_key_hash_key UNIQUE (key_hash);


--
-- Name: api_keys api_keys_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_name_key UNIQUE (name);


--
-- Name: api_keys api_keys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.api_keys
    ADD CONSTRAINT api_keys_pkey PRIMARY KEY (id);


--
-- Name: app_insights app_insights_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_insights
    ADD CONSTRAINT app_insights_pkey PRIMARY KEY (app_id);


--
-- Name: atelier_images atelier_images_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_images
    ADD CONSTRAINT atelier_images_pkey PRIMARY KEY (id);


--
-- Name: atelier_jobs atelier_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_jobs
    ADD CONSTRAINT atelier_jobs_pkey PRIMARY KEY (id);


--
-- Name: atelier_materials atelier_materials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_materials
    ADD CONSTRAINT atelier_materials_pkey PRIMARY KEY (id);


--
-- Name: atelier_versions atelier_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_versions
    ADD CONSTRAINT atelier_versions_pkey PRIMARY KEY (id);


--
-- Name: atelier_works atelier_works_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_works
    ADD CONSTRAINT atelier_works_pkey PRIMARY KEY (id);


--
-- Name: attention_rules attention_rules_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.attention_rules
    ADD CONSTRAINT attention_rules_pkey PRIMARY KEY (id);


--
-- Name: attention_rules attention_rules_rule_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.attention_rules
    ADD CONSTRAINT attention_rules_rule_key_key UNIQUE (rule_key);


--
-- Name: audit_log audit_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_log
    ADD CONSTRAINT audit_log_pkey PRIMARY KEY (id);


--
-- Name: auth_challenges auth_challenges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_challenges
    ADD CONSTRAINT auth_challenges_pkey PRIMARY KEY (id);


--
-- Name: backfill_docs backfill_docs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.backfill_docs
    ADD CONSTRAINT backfill_docs_pkey PRIMARY KEY (id);


--
-- Name: backfill_docs backfill_docs_source_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.backfill_docs
    ADD CONSTRAINT backfill_docs_source_ref_key UNIQUE (source, ref);


--
-- Name: balance_snapshots balance_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.balance_snapshots
    ADD CONSTRAINT balance_snapshots_pkey PRIMARY KEY (id);


--
-- Name: book_bookmarks book_bookmarks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_bookmarks
    ADD CONSTRAINT book_bookmarks_pkey PRIMARY KEY (id);


--
-- Name: book_chapter_artifacts book_chapter_artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chapter_artifacts
    ADD CONSTRAINT book_chapter_artifacts_pkey PRIMARY KEY (book_id, chapter_index);


--
-- Name: book_compilations book_compilations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_compilations
    ADD CONSTRAINT book_compilations_pkey PRIMARY KEY (book_id);


--
-- Name: book_compile_jobs book_compile_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_compile_jobs
    ADD CONSTRAINT book_compile_jobs_pkey PRIMARY KEY (id);


--
-- Name: book_downloads book_downloads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_downloads
    ADD CONSTRAINT book_downloads_pkey PRIMARY KEY (id);


--
-- Name: book_highlights book_highlights_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_highlights
    ADD CONSTRAINT book_highlights_pkey PRIMARY KEY (id);


--
-- Name: book_read_coverage book_read_coverage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_read_coverage
    ADD CONSTRAINT book_read_coverage_pkey PRIMARY KEY (book_id, chapter_index);


--
-- Name: book_reading_sessions book_reading_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_reading_sessions
    ADD CONSTRAINT book_reading_sessions_pkey PRIMARY KEY (id);


--
-- Name: book_reading_state book_reading_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_reading_state
    ADD CONSTRAINT book_reading_state_pkey PRIMARY KEY (book_id);


--
-- Name: briefs briefs_kind_on_date_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.briefs
    ADD CONSTRAINT briefs_kind_on_date_key UNIQUE (kind, on_date);


--
-- Name: briefs briefs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.briefs
    ADD CONSTRAINT briefs_pkey PRIMARY KEY (id);


--
-- Name: budgets budgets_category_owner_currency_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.budgets
    ADD CONSTRAINT budgets_category_owner_currency_key UNIQUE (category, owner, currency);


--
-- Name: budgets budgets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.budgets
    ADD CONSTRAINT budgets_pkey PRIMARY KEY (id);


--
-- Name: butler_chat_items butler_chat_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_chat_items
    ADD CONSTRAINT butler_chat_items_pkey PRIMARY KEY (run_id, item_id);


--
-- Name: butler_items butler_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_items
    ADD CONSTRAINT butler_items_pkey PRIMARY KEY (id);


--
-- Name: butler_notes butler_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_notes
    ADD CONSTRAINT butler_notes_pkey PRIMARY KEY (key);


--
-- Name: butler_runs butler_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_runs
    ADD CONSTRAINT butler_runs_pkey PRIMARY KEY (id);


--
-- Name: butler_schedule butler_schedule_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_schedule
    ADD CONSTRAINT butler_schedule_pkey PRIMARY KEY (job);


--
-- Name: calendar_events calendar_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_events
    ADD CONSTRAINT calendar_events_pkey PRIMARY KEY (id);


--
-- Name: calendar_gcal_instances calendar_gcal_instances_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_gcal_instances
    ADD CONSTRAINT calendar_gcal_instances_pkey PRIMARY KEY (account, calendar_id, event_id);


--
-- Name: calendar_gcal_master_sync calendar_gcal_master_sync_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_gcal_master_sync
    ADD CONSTRAINT calendar_gcal_master_sync_pkey PRIMARY KEY (account, calendar_id);


--
-- Name: calendar_gcal_reconcile calendar_gcal_reconcile_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_gcal_reconcile
    ADD CONSTRAINT calendar_gcal_reconcile_pkey PRIMARY KEY (account, calendar_id, master_event_id);


--
-- Name: calendar_gcal_series calendar_gcal_series_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_gcal_series
    ADD CONSTRAINT calendar_gcal_series_pkey PRIMARY KEY (account, calendar_id, master_event_id);


--
-- Name: calendar_sync calendar_sync_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.calendar_sync
    ADD CONSTRAINT calendar_sync_pkey PRIMARY KEY (account, calendar_id);


--
-- Name: charges charges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.charges
    ADD CONSTRAINT charges_pkey PRIMARY KEY (id);


--
-- Name: chat_attachments chat_attachments_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_attachments
    ADD CONSTRAINT chat_attachments_pkey PRIMARY KEY (id);


--
-- Name: chat_files chat_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_files
    ADD CONSTRAINT chat_files_pkey PRIMARY KEY (id);


--
-- Name: chat_message_marks chat_message_marks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_message_marks
    ADD CONSTRAINT chat_message_marks_pkey PRIMARY KEY (message_id);


--
-- Name: chat_messages chat_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (id);


--
-- Name: chat_secret_deliveries chat_secret_deliveries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_secret_deliveries
    ADD CONSTRAINT chat_secret_deliveries_pkey PRIMARY KEY (id);


--
-- Name: chat_threads chat_threads_legacy_root_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads
    ADD CONSTRAINT chat_threads_legacy_root_key UNIQUE (legacy_root);


--
-- Name: chat_threads chat_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads
    ADD CONSTRAINT chat_threads_pkey PRIMARY KEY (id);


--
-- Name: cinema_continue_hidden cinema_continue_hidden_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_continue_hidden
    ADD CONSTRAINT cinema_continue_hidden_pkey PRIMARY KEY (owner, item_id);


--
-- Name: cinema_media_jobs cinema_media_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_media_jobs
    ADD CONSTRAINT cinema_media_jobs_pkey PRIMARY KEY (id);


--
-- Name: cinema_subscriptions cinema_subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_subscriptions
    ADD CONSTRAINT cinema_subscriptions_pkey PRIMARY KEY (id);


--
-- Name: cinema_watches cinema_watches_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_watches
    ADD CONSTRAINT cinema_watches_pkey PRIMARY KEY (id);


--
-- Name: cinema_watches cinema_watches_watch_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cinema_watches
    ADD CONSTRAINT cinema_watches_watch_id_key UNIQUE (watch_id);


--
-- Name: cluster_epoch cluster_epoch_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cluster_epoch
    ADD CONSTRAINT cluster_epoch_pkey PRIMARY KEY (id);


--
-- Name: cognitive_concepts cognitive_concepts_concept_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_concepts
    ADD CONSTRAINT cognitive_concepts_concept_key_key UNIQUE (concept_key);


--
-- Name: cognitive_concepts cognitive_concepts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_concepts
    ADD CONSTRAINT cognitive_concepts_pkey PRIMARY KEY (id);


--
-- Name: cognitive_grammar_items cognitive_grammar_items_lang_pattern_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_grammar_items
    ADD CONSTRAINT cognitive_grammar_items_lang_pattern_key_key UNIQUE (lang, pattern_key);


--
-- Name: cognitive_grammar_items cognitive_grammar_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_grammar_items
    ADD CONSTRAINT cognitive_grammar_items_pkey PRIMARY KEY (id);


--
-- Name: cognitive_lexicon_items cognitive_lexicon_items_lang_lemma_sense_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_lexicon_items
    ADD CONSTRAINT cognitive_lexicon_items_lang_lemma_sense_key_key UNIQUE (lang, lemma, sense_key);


--
-- Name: cognitive_lexicon_items cognitive_lexicon_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_lexicon_items
    ADD CONSTRAINT cognitive_lexicon_items_pkey PRIMARY KEY (id);


--
-- Name: cognitive_observations cognitive_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_observations
    ADD CONSTRAINT cognitive_observations_pkey PRIMARY KEY (id);


--
-- Name: collab_letters collab_letters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.collab_letters
    ADD CONSTRAINT collab_letters_pkey PRIMARY KEY (id);


--
-- Name: collab_letters collab_letters_public_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.collab_letters
    ADD CONSTRAINT collab_letters_public_id_key UNIQUE (public_id);


--
-- Name: concerns concerns_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.concerns
    ADD CONSTRAINT concerns_key_key UNIQUE (key);


--
-- Name: concerns concerns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.concerns
    ADD CONSTRAINT concerns_pkey PRIMARY KEY (id);


--
-- Name: conclusions conclusions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.conclusions
    ADD CONSTRAINT conclusions_pkey PRIMARY KEY (id);


--
-- Name: daily_reviews daily_reviews_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.daily_reviews
    ADD CONSTRAINT daily_reviews_pkey PRIMARY KEY (on_date);


--
-- Name: day_pages day_pages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.day_pages
    ADD CONSTRAINT day_pages_pkey PRIMARY KEY (on_date, version);


--
-- Name: day_recordings day_recordings_client_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.day_recordings
    ADD CONSTRAINT day_recordings_client_id_key UNIQUE (client_id);


--
-- Name: day_recordings day_recordings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.day_recordings
    ADD CONSTRAINT day_recordings_pkey PRIMARY KEY (id);


--
-- Name: desk_card_marks desk_card_marks_desk_version_desk_stamp_card_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.desk_card_marks
    ADD CONSTRAINT desk_card_marks_desk_version_desk_stamp_card_id_key UNIQUE (desk_version, desk_stamp, card_id);


--
-- Name: desk_card_marks desk_card_marks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.desk_card_marks
    ADD CONSTRAINT desk_card_marks_pkey PRIMARY KEY (id);


--
-- Name: desk_state desk_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.desk_state
    ADD CONSTRAINT desk_state_pkey PRIMARY KEY (version);


--
-- Name: dev_deliverables dev_deliverables_event_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dev_deliverables
    ADD CONSTRAINT dev_deliverables_event_id_key UNIQUE (event_id);


--
-- Name: dev_deliverables dev_deliverables_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dev_deliverables
    ADD CONSTRAINT dev_deliverables_pkey PRIMARY KEY (id);


--
-- Name: devices devices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_pkey PRIMARY KEY (id);


--
-- Name: document_recognition_attempts document_recognition_attempts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_recognition_attempts
    ADD CONSTRAINT document_recognition_attempts_pkey PRIMARY KEY (id);


--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);


--
-- Name: dossiers dossiers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dossiers
    ADD CONSTRAINT dossiers_pkey PRIMARY KEY (id);


--
-- Name: dossiers dossiers_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dossiers
    ADD CONSTRAINT dossiers_slug_key UNIQUE (slug);


--
-- Name: energy_anchors energy_anchors_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.energy_anchors
    ADD CONSTRAINT energy_anchors_pkey PRIMARY KEY (id);


--
-- Name: escrow_orders escrow_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.escrow_orders
    ADD CONSTRAINT escrow_orders_pkey PRIMARY KEY (id);


--
-- Name: escrow_orders escrow_orders_source_ext_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.escrow_orders
    ADD CONSTRAINT escrow_orders_source_ext_id_key UNIQUE (source, ext_id);


--
-- Name: event_people event_people_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_people
    ADD CONSTRAINT event_people_pkey PRIMARY KEY (event_id, person_id);


--
-- Name: events events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT events_pkey PRIMARY KEY (id);


--
-- Name: excerpts excerpts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.excerpts
    ADD CONSTRAINT excerpts_pkey PRIMARY KEY (id);


--
-- Name: fanear_deliveries fanear_deliveries_digest_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_deliveries
    ADD CONSTRAINT fanear_deliveries_digest_key UNIQUE (digest);


--
-- Name: fanear_deliveries fanear_deliveries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_deliveries
    ADD CONSTRAINT fanear_deliveries_pkey PRIMARY KEY (id);


--
-- Name: fanear_files fanear_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_files
    ADD CONSTRAINT fanear_files_pkey PRIMARY KEY (path);


--
-- Name: fanear_notes fanear_notes_note_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_notes
    ADD CONSTRAINT fanear_notes_note_key_key UNIQUE (note_key);


--
-- Name: fanear_notes fanear_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_notes
    ADD CONSTRAINT fanear_notes_pkey PRIMARY KEY (id);


--
-- Name: gallery_media gallery_media_kind_local_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gallery_media
    ADD CONSTRAINT gallery_media_kind_local_key_key UNIQUE (kind, local_key);


--
-- Name: gallery_media gallery_media_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gallery_media
    ADD CONSTRAINT gallery_media_pkey PRIMARY KEY (id);


--
-- Name: gallery_sources gallery_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gallery_sources
    ADD CONSTRAINT gallery_sources_pkey PRIMARY KEY (service);


--
-- Name: gallery_trash gallery_trash_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gallery_trash
    ADD CONSTRAINT gallery_trash_pkey PRIMARY KEY (kind, local_key);


--
-- Name: gdrive_accounts gdrive_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gdrive_accounts
    ADD CONSTRAINT gdrive_accounts_pkey PRIMARY KEY (email);


--
-- Name: gdrive_transfer_items gdrive_transfer_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gdrive_transfer_items
    ADD CONSTRAINT gdrive_transfer_items_pkey PRIMARY KEY (job_id, src_id);


--
-- Name: gdrive_transfer_jobs gdrive_transfer_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gdrive_transfer_jobs
    ADD CONSTRAINT gdrive_transfer_jobs_pkey PRIMARY KEY (job_id);


--
-- Name: goal_logs goal_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_logs
    ADD CONSTRAINT goal_logs_pkey PRIMARY KEY (id);


--
-- Name: goal_observations goal_observations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_observations
    ADD CONSTRAINT goal_observations_pkey PRIMARY KEY (goal_id, evaluation_day);


--
-- Name: goal_steps goal_steps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_steps
    ADD CONSTRAINT goal_steps_pkey PRIMARY KEY (id);


--
-- Name: goals goals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goals
    ADD CONSTRAINT goals_pkey PRIMARY KEY (id);


--
-- Name: gps_points gps_points_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gps_points
    ADD CONSTRAINT gps_points_pkey PRIMARY KEY (id);


--
-- Name: gps_points gps_points_source_device_id_recorded_at_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gps_points
    ADD CONSTRAINT gps_points_source_device_id_recorded_at_key UNIQUE (source, device_id, recorded_at);


--
-- Name: growth_pairs growth_pairs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_pairs
    ADD CONSTRAINT growth_pairs_pkey PRIMARY KEY (id);


--
-- Name: growth_proposals growth_proposals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_proposals
    ADD CONSTRAINT growth_proposals_pkey PRIMARY KEY (id);


--
-- Name: hand_reports hand_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_reports
    ADD CONSTRAINT hand_reports_pkey PRIMARY KEY (id);


--
-- Name: hand_run_events hand_run_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_run_events
    ADD CONSTRAINT hand_run_events_pkey PRIMARY KEY (id);


--
-- Name: hands hands_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hands
    ADD CONSTRAINT hands_pkey PRIMARY KEY (id);


--
-- Name: health_metrics health_metrics_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_metrics
    ADD CONSTRAINT health_metrics_pkey PRIMARY KEY (id);


--
-- Name: health_records health_records_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_records
    ADD CONSTRAINT health_records_pkey PRIMARY KEY (id);


--
-- Name: health_samples health_samples_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_samples
    ADD CONSTRAINT health_samples_pkey PRIMARY KEY (id);


--
-- Name: health_samples health_samples_source_sample_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_samples
    ADD CONSTRAINT health_samples_source_sample_id_key UNIQUE (source, sample_id);


--
-- Name: health_tombstones health_tombstones_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_tombstones
    ADD CONSTRAINT health_tombstones_pkey PRIMARY KEY (sample_id);


--
-- Name: heart_beats heart_beats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.heart_beats
    ADD CONSTRAINT heart_beats_pkey PRIMARY KEY (id);


--
-- Name: heart_senses heart_senses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.heart_senses
    ADD CONSTRAINT heart_senses_pkey PRIMARY KEY (id);


--
-- Name: her_reach_log her_reach_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.her_reach_log
    ADD CONSTRAINT her_reach_log_pkey PRIMARY KEY (id);


--
-- Name: interactions interactions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.interactions
    ADD CONSTRAINT interactions_pkey PRIMARY KEY (id);


--
-- Name: inventory inventory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inventory
    ADD CONSTRAINT inventory_pkey PRIMARY KEY (id);


--
-- Name: inventory_runs inventory_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inventory_runs
    ADD CONSTRAINT inventory_runs_pkey PRIMARY KEY (source);


--
-- Name: inventory inventory_source_kind_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.inventory
    ADD CONSTRAINT inventory_source_kind_key_key UNIQUE (source, kind, key);


--
-- Name: invites invites_code_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invites
    ADD CONSTRAINT invites_code_hash_key UNIQUE (code_hash);


--
-- Name: invites invites_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.invites
    ADD CONSTRAINT invites_pkey PRIMARY KEY (id);


--
-- Name: iphone_snapshots iphone_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.iphone_snapshots
    ADD CONSTRAINT iphone_snapshots_pkey PRIMARY KEY (installation_id, kind);


--
-- Name: journal_embeddings journal_embeddings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_embeddings
    ADD CONSTRAINT journal_embeddings_pkey PRIMARY KEY (journal_id);


--
-- Name: journal journal_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal
    ADD CONSTRAINT journal_pkey PRIMARY KEY (id);


--
-- Name: journal_rag_embeddings journal_rag_embeddings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_rag_embeddings
    ADD CONSTRAINT journal_rag_embeddings_pkey PRIMARY KEY (journal_id, model);


--
-- Name: lesson_log lesson_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_log
    ADD CONSTRAINT lesson_log_pkey PRIMARY KEY (id);


--
-- Name: lesson_outcomes lesson_outcomes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_outcomes
    ADD CONSTRAINT lesson_outcomes_pkey PRIMARY KEY (id);


--
-- Name: life_days life_days_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_days
    ADD CONSTRAINT life_days_pkey PRIMARY KEY (tz_id, local_day);


--
-- Name: life_dirty life_dirty_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_dirty
    ADD CONSTRAINT life_dirty_pkey PRIMARY KEY (tz_id, local_day);


--
-- Name: life_episodes life_episodes_anchor_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_episodes
    ADD CONSTRAINT life_episodes_anchor_key_key UNIQUE (anchor_key);


--
-- Name: life_episodes life_episodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_episodes
    ADD CONSTRAINT life_episodes_pkey PRIMARY KEY (id);


--
-- Name: life_events life_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.life_events
    ADD CONSTRAINT life_events_pkey PRIMARY KEY (id);


--
-- Name: loop_cards loop_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.loop_cards
    ADD CONSTRAINT loop_cards_pkey PRIMARY KEY (id);


--
-- Name: machine_samples machine_samples_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.machine_samples
    ADD CONSTRAINT machine_samples_pkey PRIMARY KEY (id);


--
-- Name: mail_accounts mail_accounts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_accounts
    ADD CONSTRAINT mail_accounts_pkey PRIMARY KEY (email);


--
-- Name: mail_image_trust mail_image_trust_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_image_trust
    ADD CONSTRAINT mail_image_trust_pkey PRIMARY KEY (sender_key);


--
-- Name: mail_info mail_info_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_info
    ADD CONSTRAINT mail_info_pkey PRIMARY KEY (message_id);


--
-- Name: mail_messages mail_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT mail_messages_pkey PRIMARY KEY (id);


--
-- Name: mail_outbox mail_outbox_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_outbox
    ADD CONSTRAINT mail_outbox_pkey PRIMARY KEY (id);


--
-- Name: mail_sender_routes mail_sender_routes_match_type_match_value_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_sender_routes
    ADD CONSTRAINT mail_sender_routes_match_type_match_value_key UNIQUE (match_type, match_value);


--
-- Name: mail_sender_routes mail_sender_routes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_sender_routes
    ADD CONSTRAINT mail_sender_routes_pkey PRIMARY KEY (id);


--
-- Name: mail_threads mail_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_threads
    ADD CONSTRAINT mail_threads_pkey PRIMARY KEY (account, thread_key);


--
-- Name: mailbox_list_cache mailbox_list_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mailbox_list_cache
    ADD CONSTRAINT mailbox_list_cache_pkey PRIMARY KEY (account, cache_key, page_key);


--
-- Name: manual_subscriptions manual_subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.manual_subscriptions
    ADD CONSTRAINT manual_subscriptions_pkey PRIMARY KEY (id);


--
-- Name: map_match_cache map_match_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.map_match_cache
    ADD CONSTRAINT map_match_cache_pkey PRIMARY KEY (seg_hash);


--
-- Name: mission_slices mission_slices_mission_key_slice_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices
    ADD CONSTRAINT mission_slices_mission_key_slice_key_key UNIQUE (mission_key, slice_key);


--
-- Name: mission_slices mission_slices_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices
    ADD CONSTRAINT mission_slices_pkey PRIMARY KEY (id);


--
-- Name: missions missions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.missions
    ADD CONSTRAINT missions_pkey PRIMARY KEY (mission_key);


--
-- Name: model_calls model_calls_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.model_calls
    ADD CONSTRAINT model_calls_pkey PRIMARY KEY (id);


--
-- Name: music_art_stories music_art_stories_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_stories
    ADD CONSTRAINT music_art_stories_pkey PRIMARY KEY (id);


--
-- Name: music_art_story_scenes music_art_story_scenes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes
    ADD CONSTRAINT music_art_story_scenes_pkey PRIMARY KEY (id);


--
-- Name: music_art_story_scenes music_art_story_scenes_story_id_scene_no_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes
    ADD CONSTRAINT music_art_story_scenes_story_id_scene_no_key UNIQUE (story_id, scene_no);


--
-- Name: music_artist_links music_artist_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_artist_links
    ADD CONSTRAINT music_artist_links_pkey PRIMARY KEY (library_id, provider);


--
-- Name: music_audio_features music_audio_features_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_audio_features
    ADD CONSTRAINT music_audio_features_pkey PRIMARY KEY (song_id);


--
-- Name: music_avoid music_avoid_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_avoid
    ADD CONSTRAINT music_avoid_pkey PRIMARY KEY (owner, song_id);


--
-- Name: music_brought music_brought_owner_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_brought
    ADD CONSTRAINT music_brought_owner_ref_key UNIQUE (owner, ref);


--
-- Name: music_brought music_brought_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_brought
    ADD CONSTRAINT music_brought_pkey PRIMARY KEY (id);


--
-- Name: music_commands music_commands_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_commands
    ADD CONSTRAINT music_commands_pkey PRIMARY KEY (id);


--
-- Name: music_commands music_commands_session_id_run_id_expected_revision_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_commands
    ADD CONSTRAINT music_commands_session_id_run_id_expected_revision_key UNIQUE (session_id, run_id, expected_revision);


--
-- Name: music_cover_cache music_cover_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_cover_cache
    ADD CONSTRAINT music_cover_cache_pkey PRIMARY KEY (cache_key);


--
-- Name: music_foryou music_foryou_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_foryou
    ADD CONSTRAINT music_foryou_pkey PRIMARY KEY (owner, day);


--
-- Name: music_lore_cache music_lore_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lore_cache
    ADD CONSTRAINT music_lore_cache_pkey PRIMARY KEY (song_key);


--
-- Name: music_lore_ext_cache music_lore_ext_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lore_ext_cache
    ADD CONSTRAINT music_lore_ext_cache_pkey PRIMARY KEY (cache_key);


--
-- Name: music_lyrics_cache music_lyrics_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lyrics_cache
    ADD CONSTRAINT music_lyrics_cache_pkey PRIMARY KEY (song_id);


--
-- Name: music_lyrics_check music_lyrics_check_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lyrics_check
    ADD CONSTRAINT music_lyrics_check_pkey PRIMARY KEY (song_id);


--
-- Name: music_lyrics_hidden music_lyrics_hidden_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lyrics_hidden
    ADD CONSTRAINT music_lyrics_hidden_pkey PRIMARY KEY (song_id);


--
-- Name: music_lyrics_offset music_lyrics_offset_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lyrics_offset
    ADD CONSTRAINT music_lyrics_offset_pkey PRIMARY KEY (song_id);


--
-- Name: music_lyrics_playback music_lyrics_playback_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_lyrics_playback
    ADD CONSTRAINT music_lyrics_playback_pkey PRIMARY KEY (song_id);


--
-- Name: music_moment music_moment_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_moment
    ADD CONSTRAINT music_moment_pkey PRIMARY KEY (owner, song_id);


--
-- Name: music_mv music_mv_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_mv
    ADD CONSTRAINT music_mv_pkey PRIMARY KEY (owner, song_id);


--
-- Name: music_mv_subs music_mv_subs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_mv_subs
    ADD CONSTRAINT music_mv_subs_pkey PRIMARY KEY (video_id);


--
-- Name: music_platform_map music_platform_map_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_platform_map
    ADD CONSTRAINT music_platform_map_pkey PRIMARY KEY (library_id, provider);


--
-- Name: music_playlist_waits music_playlist_waits_owner_playlist_id_ref_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_playlist_waits
    ADD CONSTRAINT music_playlist_waits_owner_playlist_id_ref_key UNIQUE (owner, playlist_id, ref);


--
-- Name: music_playlist_waits music_playlist_waits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_playlist_waits
    ADD CONSTRAINT music_playlist_waits_pkey PRIMARY KEY (id);


--
-- Name: music_plays music_plays_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_plays
    ADD CONSTRAINT music_plays_pkey PRIMARY KEY (id);


--
-- Name: music_plays music_plays_play_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_plays
    ADD CONSTRAINT music_plays_play_id_key UNIQUE (play_id);


--
-- Name: music_rec_picks music_rec_picks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_rec_picks
    ADD CONSTRAINT music_rec_picks_pkey PRIMARY KEY (id);


--
-- Name: music_ref_image_cache music_ref_image_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_ref_image_cache
    ADD CONSTRAINT music_ref_image_cache_pkey PRIMARY KEY (url);


--
-- Name: music_sessions music_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_sessions
    ADD CONSTRAINT music_sessions_pkey PRIMARY KEY (id);


--
-- Name: music_song_art_album_prefs music_song_art_album_prefs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art_album_prefs
    ADD CONSTRAINT music_song_art_album_prefs_pkey PRIMARY KEY (album_id);


--
-- Name: music_song_art_artist_prefs music_song_art_artist_prefs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art_artist_prefs
    ADD CONSTRAINT music_song_art_artist_prefs_pkey PRIMARY KEY (artist_key);


--
-- Name: music_song_art music_song_art_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art
    ADD CONSTRAINT music_song_art_pkey PRIMARY KEY (song_id, variant);


--
-- Name: music_song_art_song_prefs music_song_art_song_prefs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art_song_prefs
    ADD CONSTRAINT music_song_art_song_prefs_pkey PRIMARY KEY (song_id);


--
-- Name: music_song_notes music_song_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_notes
    ADD CONSTRAINT music_song_notes_pkey PRIMARY KEY (id);


--
-- Name: music_title_clean music_title_clean_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_title_clean
    ADD CONSTRAINT music_title_clean_pkey PRIMARY KEY (raw_key);


--
-- Name: narrative_embeddings narrative_embeddings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.narrative_embeddings
    ADD CONSTRAINT narrative_embeddings_pkey PRIMARY KEY (source_kind, source_id);


--
-- Name: native_insights native_insights_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.native_insights
    ADD CONSTRAINT native_insights_pkey PRIMARY KEY (id);


--
-- Name: nenrin_closed nenrin_closed_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nenrin_closed
    ADD CONSTRAINT nenrin_closed_pkey PRIMARY KEY (fact_id);


--
-- Name: nijika_bridge_state nijika_bridge_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_bridge_state
    ADD CONSTRAINT nijika_bridge_state_pkey PRIMARY KEY (id);


--
-- Name: nijika_drawings nijika_drawings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_drawings
    ADD CONSTRAINT nijika_drawings_pkey PRIMARY KEY (id);


--
-- Name: nijika_inbox nijika_inbox_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inbox
    ADD CONSTRAINT nijika_inbox_pkey PRIMARY KEY (id);


--
-- Name: nijika_inner nijika_inner_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inner
    ADD CONSTRAINT nijika_inner_pkey PRIMARY KEY (id);


--
-- Name: nijika_offers nijika_offers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_offers
    ADD CONSTRAINT nijika_offers_pkey PRIMARY KEY (id);


--
-- Name: oauth_auth_codes oauth_auth_codes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_auth_codes
    ADD CONSTRAINT oauth_auth_codes_pkey PRIMARY KEY (code_hash);


--
-- Name: oauth_clients oauth_clients_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_clients
    ADD CONSTRAINT oauth_clients_pkey PRIMARY KEY (client_id);


--
-- Name: oauth_states oauth_states_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_states
    ADD CONSTRAINT oauth_states_pkey PRIMARY KEY (state);


--
-- Name: oauth_tokens oauth_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_tokens
    ADD CONSTRAINT oauth_tokens_pkey PRIMARY KEY (token_hash);


--
-- Name: observational_memory observational_memory_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.observational_memory
    ADD CONSTRAINT observational_memory_pkey PRIMARY KEY (id);


--
-- Name: ops_health ops_health_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ops_health
    ADD CONSTRAINT ops_health_pkey PRIMARY KEY (key);


--
-- Name: passkeys passkeys_credential_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.passkeys
    ADD CONSTRAINT passkeys_credential_id_key UNIQUE (credential_id);


--
-- Name: passkeys passkeys_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.passkeys
    ADD CONSTRAINT passkeys_pkey PRIMARY KEY (id);


--
-- Name: people people_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.people
    ADD CONSTRAINT people_pkey PRIMARY KEY (id);


--
-- Name: person_contacts person_contacts_person_id_email_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.person_contacts
    ADD CONSTRAINT person_contacts_person_id_email_key UNIQUE (person_id, email);


--
-- Name: person_contacts person_contacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.person_contacts
    ADD CONSTRAINT person_contacts_pkey PRIMARY KEY (id);


--
-- Name: persona_callback_receipts persona_callback_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_callback_receipts
    ADD CONSTRAINT persona_callback_receipts_pkey PRIMARY KEY (delivery_key);


--
-- Name: persona_cards persona_cards_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_cards
    ADD CONSTRAINT persona_cards_pkey PRIMARY KEY (id);


--
-- Name: persona_cards persona_cards_thread_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_cards
    ADD CONSTRAINT persona_cards_thread_id_key UNIQUE (thread_id);


--
-- Name: personal_resources personal_resources_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_resources
    ADD CONSTRAINT personal_resources_pkey PRIMARY KEY (id);


--
-- Name: personal_resources personal_resources_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.personal_resources
    ADD CONSTRAINT personal_resources_slug_key UNIQUE (slug);


--
-- Name: photo_assets photo_assets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.photo_assets
    ADD CONSTRAINT photo_assets_pkey PRIMARY KEY (uuid);


--
-- Name: photo_ocr_notes photo_ocr_notes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.photo_ocr_notes
    ADD CONSTRAINT photo_ocr_notes_pkey PRIMARY KEY (asset_id);


--
-- Name: place_visits place_visits_client_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.place_visits
    ADD CONSTRAINT place_visits_client_id_key UNIQUE (client_id);


--
-- Name: place_visits place_visits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.place_visits
    ADD CONSTRAINT place_visits_pkey PRIMARY KEY (id);


--
-- Name: portrait_embeddings portrait_embeddings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portrait_embeddings
    ADD CONSTRAINT portrait_embeddings_pkey PRIMARY KEY (portrait_id, model);


--
-- Name: portrait_items portrait_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portrait_items
    ADD CONSTRAINT portrait_items_pkey PRIMARY KEY (id);


--
-- Name: private_ai_letters private_ai_letters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_pkey PRIMARY KEY (id);


--
-- Name: private_ai_letters private_ai_letters_reply_to_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_reply_to_key UNIQUE (reply_to);


--
-- Name: private_ai_letters private_ai_letters_sender_id_request_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_sender_id_request_id_key UNIQUE (sender_id, request_id);


--
-- Name: private_ai_letters private_ai_letters_task_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_task_id_key UNIQUE (task_id);


--
-- Name: proactivity_reach_decisions proactivity_reach_decisions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proactivity_reach_decisions
    ADD CONSTRAINT proactivity_reach_decisions_pkey PRIMARY KEY (id);


--
-- Name: probe_history probe_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.probe_history
    ADD CONSTRAINT probe_history_pkey PRIMARY KEY (url, at);


--
-- Name: project_digests project_digests_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_digests
    ADD CONSTRAINT project_digests_pkey PRIMARY KEY (project);


--
-- Name: project_repos project_repos_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.project_repos
    ADD CONSTRAINT project_repos_pkey PRIMARY KEY (project);


--
-- Name: promises promises_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promises
    ADD CONSTRAINT promises_pkey PRIMARY KEY (id);


--
-- Name: push_deliveries push_deliveries_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_deliveries
    ADD CONSTRAINT push_deliveries_pkey PRIMARY KEY (id);


--
-- Name: push_endpoints push_endpoints_installation_id_token_kind_activity_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_endpoints
    ADD CONSTRAINT push_endpoints_installation_id_token_kind_activity_id_key UNIQUE (installation_id, token_kind, activity_id);


--
-- Name: push_endpoints push_endpoints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_endpoints
    ADD CONSTRAINT push_endpoints_pkey PRIMARY KEY (id);


--
-- Name: push_subscriptions push_subscriptions_endpoint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_subscriptions
    ADD CONSTRAINT push_subscriptions_endpoint_key UNIQUE (endpoint);


--
-- Name: push_subscriptions push_subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_subscriptions
    ADD CONSTRAINT push_subscriptions_pkey PRIMARY KEY (id);


--
-- Name: quota_runs quota_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.quota_runs
    ADD CONSTRAINT quota_runs_pkey PRIMARY KEY (source);


--
-- Name: quotas quotas_auto_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.quotas
    ADD CONSTRAINT quotas_auto_key_key UNIQUE (auto_key);


--
-- Name: quotas quotas_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.quotas
    ADD CONSTRAINT quotas_pkey PRIMARY KEY (id);


--
-- Name: recording_sentences recording_sentences_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recording_sentences
    ADD CONSTRAINT recording_sentences_pkey PRIMARY KEY (chunk_id, seq);


--
-- Name: recording_sessions recording_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recording_sessions
    ADD CONSTRAINT recording_sessions_pkey PRIMARY KEY (id);


--
-- Name: recording_sessions recording_sessions_session_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recording_sessions
    ADD CONSTRAINT recording_sessions_session_key_key UNIQUE (session_key);


--
-- Name: relayed_consent_uses relayed_consent_uses_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consent_uses
    ADD CONSTRAINT relayed_consent_uses_pkey PRIMARY KEY (id);


--
-- Name: relayed_consents relayed_consents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consents
    ADD CONSTRAINT relayed_consents_pkey PRIMARY KEY (id);


--
-- Name: relayed_consents relayed_consents_public_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consents
    ADD CONSTRAINT relayed_consents_public_id_key UNIQUE (public_id);


--
-- Name: review_analysis_items review_analysis_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_analysis_items
    ADD CONSTRAINT review_analysis_items_pkey PRIMARY KEY (id);


--
-- Name: review_day_cuts review_day_cuts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_day_cuts
    ADD CONSTRAINT review_day_cuts_pkey PRIMARY KEY (on_date);


--
-- Name: review_runs review_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_runs
    ADD CONSTRAINT review_runs_pkey PRIMARY KEY (id);


--
-- Name: review_runs review_runs_session_key_kind_payload_digest_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_runs
    ADD CONSTRAINT review_runs_session_key_kind_payload_digest_key UNIQUE (session_key, kind, payload_digest);


--
-- Name: routines routines_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routines
    ADD CONSTRAINT routines_pkey PRIMARY KEY (id);


--
-- Name: row_history row_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.row_history
    ADD CONSTRAINT row_history_pkey PRIMARY KEY (id);


--
-- Name: sanctuary_creations sanctuary_creations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_creations
    ADD CONSTRAINT sanctuary_creations_pkey PRIMARY KEY (id);


--
-- Name: sanctuary_creations sanctuary_creations_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_creations
    ADD CONSTRAINT sanctuary_creations_slug_key UNIQUE (slug);


--
-- Name: sanctuary_kv sanctuary_kv_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_kv
    ADD CONSTRAINT sanctuary_kv_pkey PRIMARY KEY (creation_id, k);


--
-- Name: sanctuary_versions sanctuary_versions_creation_id_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_versions
    ADD CONSTRAINT sanctuary_versions_creation_id_version_key UNIQUE (creation_id, version);


--
-- Name: sanctuary_versions sanctuary_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_versions
    ADD CONSTRAINT sanctuary_versions_pkey PRIMARY KEY (id);


--
-- Name: screen_hourly_cache screen_hourly_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screen_hourly_cache
    ADD CONSTRAINT screen_hourly_cache_pkey PRIMARY KEY (hour_utc, kind, host);


--
-- Name: screen_hourly_watermark screen_hourly_watermark_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.screen_hourly_watermark
    ADD CONSTRAINT screen_hourly_watermark_pkey PRIMARY KEY (kind);


--
-- Name: search_index_watermark search_index_watermark_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_index_watermark
    ADD CONSTRAINT search_index_watermark_pkey PRIMARY KEY (entity_kind);


--
-- Name: search_tokens_index search_tokens_index_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_tokens_index
    ADD CONSTRAINT search_tokens_index_pkey PRIMARY KEY (entity_kind, entity_id, is_sealed);


--
-- Name: sessions sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT sessions_pkey PRIMARY KEY (token_hash);


--
-- Name: settings settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.settings
    ADD CONSTRAINT settings_pkey PRIMARY KEY (key);


--
-- Name: shield_events shield_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shield_events
    ADD CONSTRAINT shield_events_pkey PRIMARY KEY (id);


--
-- Name: shop_orders shop_orders_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shop_orders
    ADD CONSTRAINT shop_orders_pkey PRIMARY KEY (id);


--
-- Name: shop_orders shop_orders_source_ext_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.shop_orders
    ADD CONSTRAINT shop_orders_source_ext_id_key UNIQUE (source, ext_id);


--
-- Name: site_message_states site_message_states_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.site_message_states
    ADD CONSTRAINT site_message_states_pkey PRIMARY KEY (platform, conversation_key);


--
-- Name: space_commands space_commands_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_commands
    ADD CONSTRAINT space_commands_pkey PRIMARY KEY (id);


--
-- Name: space_commands space_commands_session_id_run_id_expected_revision_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_commands
    ADD CONSTRAINT space_commands_session_id_run_id_expected_revision_key UNIQUE (session_id, run_id, expected_revision);


--
-- Name: space_friction_signals space_friction_signals_dedupe_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_friction_signals
    ADD CONSTRAINT space_friction_signals_dedupe_key_key UNIQUE (dedupe_key);


--
-- Name: space_friction_signals space_friction_signals_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_friction_signals
    ADD CONSTRAINT space_friction_signals_pkey PRIMARY KEY (id);


--
-- Name: space_presence space_presence_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_presence
    ADD CONSTRAINT space_presence_pkey PRIMARY KEY (id);


--
-- Name: space_sessions space_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_sessions
    ADD CONSTRAINT space_sessions_pkey PRIMARY KEY (id);


--
-- Name: space_wallpaper space_wallpaper_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_wallpaper
    ADD CONSTRAINT space_wallpaper_pkey PRIMARY KEY (id);


--
-- Name: speaker_aliases speaker_aliases_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.speaker_aliases
    ADD CONSTRAINT speaker_aliases_pkey PRIMARY KEY (alias_name);


--
-- Name: stage_cartridges stage_cartridges_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stage_cartridges
    ADD CONSTRAINT stage_cartridges_pkey PRIMARY KEY (slug);


--
-- Name: subscription_mail_links subscription_mail_links_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_mail_links
    ADD CONSTRAINT subscription_mail_links_pkey PRIMARY KEY (message_id, subscription_id);


--
-- Name: subscription_mutes subscription_mutes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_mutes
    ADD CONSTRAINT subscription_mutes_pkey PRIMARY KEY (sub_key);


--
-- Name: t3_activity_events t3_activity_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.t3_activity_events
    ADD CONSTRAINT t3_activity_events_pkey PRIMARY KEY (id);


--
-- Name: t3_threads t3_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.t3_threads
    ADD CONSTRAINT t3_threads_pkey PRIMARY KEY (environment_id, thread_id);


--
-- Name: task_approval_denials task_approval_denials_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_denials
    ADD CONSTRAINT task_approval_denials_pkey PRIMARY KEY (id);


--
-- Name: task_approval_denials task_approval_denials_task_thread_id_task_generation_finger_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_denials
    ADD CONSTRAINT task_approval_denials_task_thread_id_task_generation_finger_key UNIQUE (task_thread_id, task_generation, fingerprint);


--
-- Name: task_approval_grants task_approval_grants_fingerprint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_grants
    ADD CONSTRAINT task_approval_grants_fingerprint_key UNIQUE (fingerprint);


--
-- Name: task_approval_grants task_approval_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_grants
    ADD CONSTRAINT task_approval_grants_pkey PRIMARY KEY (id);


--
-- Name: task_approval_resumes task_approval_resumes_approval_item_id_task_thread_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_resumes
    ADD CONSTRAINT task_approval_resumes_approval_item_id_task_thread_id_key UNIQUE (approval_item_id, task_thread_id);


--
-- Name: task_approval_resumes task_approval_resumes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_resumes
    ADD CONSTRAINT task_approval_resumes_pkey PRIMARY KEY (id);


--
-- Name: task_approval_resumes task_approval_resumes_resume_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_resumes
    ADD CONSTRAINT task_approval_resumes_resume_idempotency_key_key UNIQUE (resume_idempotency_key);


--
-- Name: task_artifact_evidence task_artifact_evidence_artifact_uid_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_artifact_evidence
    ADD CONSTRAINT task_artifact_evidence_artifact_uid_key UNIQUE (artifact_uid);


--
-- Name: task_artifact_evidence task_artifact_evidence_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_artifact_evidence
    ADD CONSTRAINT task_artifact_evidence_pkey PRIMARY KEY (id);


--
-- Name: task_event_triggers task_event_triggers_event_fingerprint_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_event_triggers
    ADD CONSTRAINT task_event_triggers_event_fingerprint_key UNIQUE (event_fingerprint);


--
-- Name: task_event_triggers task_event_triggers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_event_triggers
    ADD CONSTRAINT task_event_triggers_pkey PRIMARY KEY (id);


--
-- Name: task_event_triggers task_event_triggers_start_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_event_triggers
    ADD CONSTRAINT task_event_triggers_start_idempotency_key_key UNIQUE (start_idempotency_key);


--
-- Name: task_executions task_executions_launch_request_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_executions
    ADD CONSTRAINT task_executions_launch_request_id_key UNIQUE (launch_request_id);


--
-- Name: task_executions task_executions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_executions
    ADD CONSTRAINT task_executions_pkey PRIMARY KEY (id);


--
-- Name: task_receipts_dedup_archive task_receipts_dedup_archive_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts_dedup_archive
    ADD CONSTRAINT task_receipts_dedup_archive_pkey PRIMARY KEY (original_id);


--
-- Name: task_receipts task_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts
    ADD CONSTRAINT task_receipts_pkey PRIMARY KEY (id);


--
-- Name: task_receipts task_receipts_task_thread_id_task_generation_receipt_kind_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts
    ADD CONSTRAINT task_receipts_task_thread_id_task_generation_receipt_kind_key UNIQUE (task_thread_id, task_generation, receipt_kind);


--
-- Name: task_tool_journal task_tool_journal_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_tool_journal
    ADD CONSTRAINT task_tool_journal_pkey PRIMARY KEY (id);


--
-- Name: task_tool_journal task_tool_journal_task_thread_id_task_generation_tool_call__key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_tool_journal
    ADD CONSTRAINT task_tool_journal_task_thread_id_task_generation_tool_call__key UNIQUE (task_thread_id, task_generation, tool_call_id);


--
-- Name: task_turns task_turns_assistant_message_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_turns
    ADD CONSTRAINT task_turns_assistant_message_id_key UNIQUE (assistant_message_id);


--
-- Name: task_turns task_turns_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_turns
    ADD CONSTRAINT task_turns_pkey PRIMARY KEY (id);


--
-- Name: together_talks together_talks_external_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.together_talks
    ADD CONSTRAINT together_talks_external_id_key UNIQUE (external_id);


--
-- Name: together_talks together_talks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.together_talks
    ADD CONSTRAINT together_talks_pkey PRIMARY KEY (id);


--
-- Name: told told_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.told
    ADD CONSTRAINT told_pkey PRIMARY KEY (key);


--
-- Name: transactions transactions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_pkey PRIMARY KEY (id);


--
-- Name: transit_taps transit_taps_ext_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transit_taps
    ADD CONSTRAINT transit_taps_ext_id_key UNIQUE (ext_id);


--
-- Name: transit_taps transit_taps_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transit_taps
    ADD CONSTRAINT transit_taps_pkey PRIMARY KEY (id);


--
-- Name: viewer_sessions viewer_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.viewer_sessions
    ADD CONSTRAINT viewer_sessions_pkey PRIMARY KEY (id);


--
-- Name: viewer_sessions viewer_sessions_token_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.viewer_sessions
    ADD CONSTRAINT viewer_sessions_token_hash_key UNIQUE (token_hash);


--
-- Name: voice_asr_failures voice_asr_failures_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_asr_failures
    ADD CONSTRAINT voice_asr_failures_pkey PRIMARY KEY (drive_file_id);


--
-- Name: voice_asr_jobs voice_asr_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_asr_jobs
    ADD CONSTRAINT voice_asr_jobs_pkey PRIMARY KEY (chunk_id);


--
-- Name: voice_chunks voice_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_chunks
    ADD CONSTRAINT voice_chunks_pkey PRIMARY KEY (chunk_id);


--
-- Name: voice_embeddings voice_embeddings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_embeddings
    ADD CONSTRAINT voice_embeddings_pkey PRIMARY KEY (chunk_id, seq);


--
-- Name: voice_marks voice_marks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_marks
    ADD CONSTRAINT voice_marks_pkey PRIMARY KEY (chunk_id, seq);


--
-- Name: voiceprints voiceprints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voiceprints
    ADD CONSTRAINT voiceprints_pkey PRIMARY KEY (id);


--
-- Name: watch_bookmarks watch_bookmarks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.watch_bookmarks
    ADD CONSTRAINT watch_bookmarks_pkey PRIMARY KEY (id);


--
-- Name: watch_fingerprints watch_fingerprints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.watch_fingerprints
    ADD CONSTRAINT watch_fingerprints_pkey PRIMARY KEY (key);


--
-- Name: watch_state watch_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.watch_state
    ADD CONSTRAINT watch_state_pkey PRIMARY KEY (key);


--
-- Name: wechat_chats wechat_chats_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_chats
    ADD CONSTRAINT wechat_chats_pkey PRIMARY KEY (talker_id);


--
-- Name: wechat_sessions wechat_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_sessions
    ADD CONSTRAINT wechat_sessions_pkey PRIMARY KEY (id);


--
-- Name: wechat_sessions wechat_sessions_session_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_sessions
    ADD CONSTRAINT wechat_sessions_session_key_key UNIQUE (session_key);


--
-- Name: wishes wishes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wishes
    ADD CONSTRAINT wishes_pkey PRIMARY KEY (id);


--
-- Name: wishes wishes_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wishes
    ADD CONSTRAINT wishes_slug_key UNIQUE (slug);


--
-- Name: workshop_artifact_versions workshop_artifact_versions_artifact_id_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifact_versions
    ADD CONSTRAINT workshop_artifact_versions_artifact_id_version_key UNIQUE (artifact_id, version);


--
-- Name: workshop_artifact_versions workshop_artifact_versions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifact_versions
    ADD CONSTRAINT workshop_artifact_versions_pkey PRIMARY KEY (id);


--
-- Name: workshop_artifacts workshop_artifacts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifacts
    ADD CONSTRAINT workshop_artifacts_pkey PRIMARY KEY (id);


--
-- Name: workshop_artifacts workshop_artifacts_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifacts
    ADD CONSTRAINT workshop_artifacts_slug_key UNIQUE (slug);


--
-- Name: workshop_start_receipts workshop_start_receipts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_start_receipts
    ADD CONSTRAINT workshop_start_receipts_pkey PRIMARY KEY (request_id);


--
-- Name: atelier_images_blob_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_images_blob_key_idx ON public.atelier_images USING btree (blob_key) WHERE (blob_key IS NOT NULL);


--
-- Name: atelier_images_results; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_images_results ON public.atelier_images USING btree (created_at DESC) WHERE (role = 'result'::text);


--
-- Name: atelier_images_version; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_images_version ON public.atelier_images USING btree (version_id, id);


--
-- Name: atelier_jobs_awaiting; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_jobs_awaiting ON public.atelier_jobs USING btree (id) WHERE (state = 'awaiting'::text);


--
-- Name: atelier_jobs_client_token; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_jobs_client_token ON public.atelier_jobs USING btree (client_token) WHERE (client_token IS NOT NULL);


--
-- Name: atelier_jobs_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_jobs_open ON public.atelier_jobs USING btree (id) WHERE (state = ANY (ARRAY['queued'::text, 'running'::text]));


--
-- Name: atelier_jobs_version; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_jobs_version ON public.atelier_jobs USING btree (version_id, id DESC);


--
-- Name: atelier_versions_work; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_versions_work ON public.atelier_versions USING btree (work_id, id);


--
-- Name: atelier_works_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX atelier_works_updated ON public.atelier_works USING btree (updated_at DESC);


--
-- Name: audit_log_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX audit_log_at_idx ON public.audit_log USING btree (at DESC);


--
-- Name: backfill_docs_pending_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX backfill_docs_pending_idx ON public.backfill_docs USING btree (source, kind) WHERE ((applied IS NULL) OR (extracted IS NULL));


--
-- Name: balance_snapshots_account_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX balance_snapshots_account_idx ON public.balance_snapshots USING btree (account_id, on_date DESC);


--
-- Name: briefs_slug_uq; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX briefs_slug_uq ON public.briefs USING btree (slug) WHERE (slug <> ''::text);


--
-- Name: butler_items_atype_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_atype_idx ON public.butler_items USING btree (atype, created_at DESC);


--
-- Name: butler_items_basis_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_basis_idx ON public.butler_items USING btree (basis) WHERE (basis IS NOT NULL);


--
-- Name: butler_items_bridge_task; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_bridge_task ON public.butler_items USING btree (bridge_task_id) WHERE (bridge_task_id IS NOT NULL);


--
-- Name: butler_items_concern_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_concern_key_idx ON public.butler_items USING btree (concern_key) WHERE (concern_key <> ''::text);


--
-- Name: butler_items_declined_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_declined_idx ON public.butler_items USING gin (declined);


--
-- Name: butler_items_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_key_idx ON public.butler_items USING btree (key, created_at DESC);


--
-- Name: butler_items_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_status_idx ON public.butler_items USING btree (status, created_at DESC);


--
-- Name: butler_items_targets_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_items_targets_idx ON public.butler_items USING gin (targets);


--
-- Name: butler_runs_job_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX butler_runs_job_idx ON public.butler_runs USING btree (job, started_at DESC);


--
-- Name: calendar_events_pending_sync_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_pending_sync_idx ON public.calendar_events USING btree (sync_state) WHERE (sync_state = ANY (ARRAY['pending_push'::text, 'pending_delete'::text]));


--
-- Name: calendar_events_raw_ics_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_raw_ics_start_idx ON public.calendar_events USING btree (start_at) WHERE ((raw_ics <> ''::text) AND (status <> 'cancelled'::text));


--
-- Name: calendar_events_seq_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_seq_idx ON public.calendar_events USING btree (seq);


--
-- Name: calendar_events_series; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_series ON public.calendar_events USING btree (series_id) WHERE (series_id <> ''::text);


--
-- Name: calendar_events_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_start_idx ON public.calendar_events USING btree (start_at) WHERE (status <> 'cancelled'::text);


--
-- Name: calendar_events_uid_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX calendar_events_uid_idx ON public.calendar_events USING btree (uid);


--
-- Name: charges_merchant_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX charges_merchant_idx ON public.charges USING btree (lower(merchant), lower(product), charged_on DESC);


--
-- Name: charges_order_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX charges_order_idx ON public.charges USING btree (lower(merchant), order_ref) WHERE (order_ref <> ''::text);


--
-- Name: chat_message_marks_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_message_marks_at ON public.chat_message_marks USING btree (updated_at DESC);


--
-- Name: chat_messages_run_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_messages_run_idx ON public.chat_messages USING btree (run_id) WHERE (run_id IS NOT NULL);


--
-- Name: chat_messages_thread_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_messages_thread_idx ON public.chat_messages USING btree (thread_id, id);


--
-- Name: chat_threads_created_by_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_threads_created_by_idx ON public.chat_threads USING btree (created_by) WHERE (created_by <> ''::text);


--
-- Name: chat_threads_list_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX chat_threads_list_idx ON public.chat_threads USING btree (archived, updated_at DESC);


--
-- Name: chat_threads_pin_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX chat_threads_pin_key_idx ON public.chat_threads USING btree (pin_key) WHERE (pin_key IS NOT NULL);


--
-- Name: cinema_discovery_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX cinema_discovery_active ON public.cinema_media_jobs USING btree (target_kind, tmdb_id, season_no) WHERE ((target_kind IS NOT NULL) AND (status = ANY (ARRAY['queued'::text, 'searching'::text, 'waiting'::text, 'checking'::text, 'submitted'::text])));


--
-- Name: cinema_media_jobs_owner_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_media_jobs_owner_day ON public.cinema_media_jobs USING btree (owner, day DESC, id DESC);


--
-- Name: cinema_media_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_media_jobs_status ON public.cinema_media_jobs USING btree (owner, status);


--
-- Name: cinema_subscriptions_media; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_subscriptions_media ON public.cinema_subscriptions USING btree (owner, media_source, media_id);


--
-- Name: cinema_subscriptions_owner_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_subscriptions_owner_day ON public.cinema_subscriptions USING btree (owner, day DESC, id DESC);


--
-- Name: cinema_subscriptions_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_subscriptions_status ON public.cinema_subscriptions USING btree (owner, status);


--
-- Name: cinema_watches_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_watches_owner_time ON public.cinema_watches USING btree (owner, started_at DESC);


--
-- Name: cinema_watches_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX cinema_watches_time ON public.cinema_watches USING btree (started_at DESC);


--
-- Name: collab_letters_waiting_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX collab_letters_waiting_idx ON public.collab_letters USING btree (id) WHERE (state = 'waiting'::text);


--
-- Name: concerns_next_look_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX concerns_next_look_idx ON public.concerns USING btree (next_look) WHERE (next_look IS NOT NULL);


--
-- Name: concerns_open_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX concerns_open_idx ON public.concerns USING btree (weight DESC) WHERE (status = 'open'::text);


--
-- Name: conclusions_domain_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX conclusions_domain_date_idx ON public.conclusions USING btree (domain, on_date DESC);


--
-- Name: conclusions_origin_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX conclusions_origin_idx ON public.conclusions USING btree (origin) WHERE (origin <> ''::text);


--
-- Name: conclusions_title_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX conclusions_title_trgm ON public.conclusions USING gin (title public.gin_trgm_ops);


--
-- Name: day_recordings_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX day_recordings_day_idx ON public.day_recordings USING btree (on_date, started_at);


--
-- Name: day_recordings_open_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX day_recordings_open_idx ON public.day_recordings USING btree (started_at) WHERE (digested_at IS NULL);


--
-- Name: documents_expires_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX documents_expires_idx ON public.documents USING btree (expires_on) WHERE ((NOT archived) AND (expires_on IS NOT NULL));


--
-- Name: event_people_person_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX event_people_person_idx ON public.event_people USING btree (person_id);


--
-- Name: events_inbox_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX events_inbox_idx ON public.events USING btree (received_at DESC) WHERE (status = 'inbox'::text);


--
-- Name: events_pending_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX events_pending_idx ON public.events USING btree (id) WHERE (status = 'new'::text);


--
-- Name: events_received_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX events_received_idx ON public.events USING btree (source, received_at DESC);


--
-- Name: events_source_ext_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX events_source_ext_idx ON public.events USING btree (source, external_id) WHERE (external_id IS NOT NULL);


--
-- Name: events_source_hash_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX events_source_hash_idx ON public.events USING btree (source, hash) WHERE (external_id IS NULL);


--
-- Name: events_source_kind_occurred_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX events_source_kind_occurred_idx ON public.events USING btree (source, kind, occurred_at DESC);


--
-- Name: excerpts_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX excerpts_date_idx ON public.excerpts USING btree (on_date DESC);


--
-- Name: excerpts_origin_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX excerpts_origin_idx ON public.excerpts USING btree (origin) WHERE (origin <> ''::text);


--
-- Name: excerpts_text_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX excerpts_text_trgm ON public.excerpts USING gin (text public.gin_trgm_ops);


--
-- Name: fanear_deliveries_received_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX fanear_deliveries_received_idx ON public.fanear_deliveries USING btree (received_at DESC);


--
-- Name: fanear_files_updated_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX fanear_files_updated_idx ON public.fanear_files USING btree (updated_at DESC);


--
-- Name: fanear_notes_open_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX fanear_notes_open_idx ON public.fanear_notes USING btree (updated_at DESC) WHERE (digested_at IS NULL);


--
-- Name: gallery_media_cat_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX gallery_media_cat_idx ON public.gallery_media USING btree (kind, cat);


--
-- Name: gallery_media_photos_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX gallery_media_photos_idx ON public.gallery_media USING btree (photos_media_id) WHERE (photos_media_id <> ''::text);


--
-- Name: goal_logs_goal_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX goal_logs_goal_idx ON public.goal_logs USING btree (goal_id, on_date DESC);


--
-- Name: goal_steps_goal_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX goal_steps_goal_idx ON public.goal_steps USING btree (goal_id, done, ord, id);


--
-- Name: goals_title_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX goals_title_trgm ON public.goals USING gin (title public.gin_trgm_ops);


--
-- Name: growth_pairs_message; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX growth_pairs_message ON public.growth_pairs USING btree (message_id) WHERE (message_id IS NOT NULL);


--
-- Name: hand_reports_item_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX hand_reports_item_idx ON public.hand_reports USING btree (item_id, created_at DESC);


--
-- Name: health_metrics_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX health_metrics_idx ON public.health_metrics USING btree (kind, on_date DESC);


--
-- Name: health_metrics_import_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX health_metrics_import_day_idx ON public.health_metrics USING btree (on_date, kind) WHERE (source = 'apple_health'::text);


--
-- Name: health_samples_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX health_samples_day_idx ON public.health_samples USING btree (on_date, kind);


--
-- Name: heart_beats_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX heart_beats_at_idx ON public.heart_beats USING btree (at DESC);


--
-- Name: heart_senses_unseen_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX heart_senses_unseen_idx ON public.heart_senses USING btree (id) WHERE (NOT seen);


--
-- Name: her_reach_log_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX her_reach_log_at ON public.her_reach_log USING btree (created_at DESC);


--
-- Name: her_reach_log_delivery_key_uidx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX her_reach_log_delivery_key_uidx ON public.her_reach_log USING btree (delivery_key) WHERE ((delivery_key <> ''::text) AND (held = ''::text));


--
-- Name: her_reach_log_subject_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX her_reach_log_subject_idx ON public.her_reach_log USING btree (subject_key, id DESC) WHERE ((subject_key <> ''::text) AND (held = ''::text));


--
-- Name: idx_adhd_sessions_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_adhd_sessions_active ON public.adhd_sessions USING btree (status, kind, started_at DESC);


--
-- Name: idx_atelier_images_archived; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_atelier_images_archived ON public.atelier_images USING btree (version_id) WHERE (archived_at IS NOT NULL);


--
-- Name: idx_atelier_images_defect_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_atelier_images_defect_tags ON public.atelier_images USING gin (defect_tags) WHERE (cardinality(defect_tags) > 0);


--
-- Name: idx_atelier_images_taste_tags; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_atelier_images_taste_tags ON public.atelier_images USING gin (taste_tags) WHERE (cardinality(taste_tags) > 0);


--
-- Name: idx_book_bookmarks_book; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_bookmarks_book ON public.book_bookmarks USING btree (book_id, created_at DESC);


--
-- Name: idx_book_chapter_artifacts_content; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_chapter_artifacts_content ON public.book_chapter_artifacts USING btree (book_id, is_content, chapter_index);


--
-- Name: idx_book_chapter_artifacts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_chapter_artifacts_status ON public.book_chapter_artifacts USING btree (book_id, status, chapter_index);


--
-- Name: idx_book_compile_jobs_pick; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_compile_jobs_pick ON public.book_compile_jobs USING btree (priority, id) WHERE (state = 'queued'::text);


--
-- Name: idx_book_downloads_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_downloads_created_at ON public.book_downloads USING btree (created_at DESC, id DESC);


--
-- Name: idx_book_downloads_zlib_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_downloads_zlib_ref ON public.book_downloads USING btree (zlib_ref) WHERE (zlib_ref <> ''::text);


--
-- Name: idx_book_highlights_book; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_highlights_book ON public.book_highlights USING btree (book_id, created_at DESC);


--
-- Name: idx_book_highlights_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_highlights_created ON public.book_highlights USING btree (created_at DESC);


--
-- Name: idx_book_reading_sessions_book; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_reading_sessions_book ON public.book_reading_sessions USING btree (book_id, ended_at DESC);


--
-- Name: idx_book_reading_sessions_started; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_reading_sessions_started ON public.book_reading_sessions USING btree (started_at DESC);


--
-- Name: idx_butler_items_parent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_butler_items_parent ON public.butler_items USING btree (parent_item_id) WHERE (parent_item_id IS NOT NULL);


--
-- Name: idx_chat_messages_thread_client_nonce; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_chat_messages_thread_client_nonce ON public.chat_messages USING btree (thread_id, client_nonce) WHERE ((client_nonce IS NOT NULL) AND (role = 'user'::text));


--
-- Name: idx_chat_secret_deliveries_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_secret_deliveries_expires ON public.chat_secret_deliveries USING btree (expires_at);


--
-- Name: idx_chat_threads_parent_message; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_threads_parent_message ON public.chat_threads USING btree (parent_message_id) WHERE (parent_message_id IS NOT NULL);


--
-- Name: idx_chat_threads_task_kind_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_threads_task_kind_status ON public.chat_threads USING btree (thread_kind, task_status, updated_at DESC) WHERE (thread_kind = 'task'::text);


--
-- Name: idx_chat_threads_task_resume_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_threads_task_resume_pending ON public.chat_threads USING btree (task_resume_requested_at) WHERE ((thread_kind = 'task'::text) AND task_resume_pending);


--
-- Name: idx_chat_threads_task_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_threads_task_source ON public.chat_threads USING btree (task_source, updated_at DESC) WHERE ((thread_kind = 'task'::text) AND (NOT archived));


--
-- Name: idx_chat_threads_task_workshop; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_threads_task_workshop ON public.chat_threads USING btree (task_workshop_id) WHERE ((thread_kind = 'task'::text) AND (task_workshop_id <> ''::text));


--
-- Name: idx_cognitive_lexicon_lang; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognitive_lexicon_lang ON public.cognitive_lexicon_items USING btree (lang, meaning_state);


--
-- Name: idx_cognitive_observations_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_cognitive_observations_recent ON public.cognitive_observations USING btree (created_at DESC);


--
-- Name: idx_desk_card_marks_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_desk_card_marks_created ON public.desk_card_marks USING btree (created_at DESC);


--
-- Name: idx_desk_state_current; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_desk_state_current ON public.desk_state USING btree (is_current, version DESC);


--
-- Name: idx_dev_deliverables_project_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dev_deliverables_project_updated ON public.dev_deliverables USING btree (project, updated_at DESC);


--
-- Name: idx_dev_deliverables_state_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dev_deliverables_state_updated ON public.dev_deliverables USING btree (state, updated_at DESC);


--
-- Name: idx_dossiers_status_prio; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dossiers_status_prio ON public.dossiers USING btree (status, priority DESC, updated_at DESC);


--
-- Name: idx_energy_anchors_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_energy_anchors_day ON public.energy_anchors USING btree (local_day DESC, recorded_at DESC);


--
-- Name: idx_escrow_orders_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_escrow_orders_active ON public.escrow_orders USING btree (owner, ordered_on DESC) WHERE (stage = ANY (ARRAY['awaiting_payment'::text, 'awaiting_shipment'::text, 'awaiting_settlement'::text]));


--
-- Name: idx_gcal_instances_master; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gcal_instances_master ON public.calendar_gcal_instances USING btree (account, calendar_id, master_event_id);


--
-- Name: idx_gdrive_transfer_items_job_seq; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gdrive_transfer_items_job_seq ON public.gdrive_transfer_items USING btree (job_id, seq);


--
-- Name: idx_gdrive_transfer_items_job_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gdrive_transfer_items_job_status ON public.gdrive_transfer_items USING btree (job_id, status);


--
-- Name: idx_gdrive_transfer_jobs_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gdrive_transfer_jobs_updated ON public.gdrive_transfer_jobs USING btree (updated_at DESC);


--
-- Name: idx_goal_observations_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_goal_observations_day ON public.goal_observations USING btree (evaluation_day DESC);


--
-- Name: idx_gps_points_recorded_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_gps_points_recorded_at ON public.gps_points USING btree (recorded_at);


--
-- Name: idx_hand_run_events_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hand_run_events_created ON public.hand_run_events USING btree (created_at DESC);


--
-- Name: idx_hand_run_events_event_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hand_run_events_event_id ON public.hand_run_events USING btree (event_id, id);


--
-- Name: idx_hand_run_events_item_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hand_run_events_item_id ON public.hand_run_events USING btree (item_id, id);


--
-- Name: idx_journal_rag_embeddings_model; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_journal_rag_embeddings_model ON public.journal_rag_embeddings USING btree (model);


--
-- Name: idx_life_days_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_life_days_recent ON public.life_days USING btree (tz_id, local_day DESC);


--
-- Name: idx_life_dirty_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_life_dirty_pending ON public.life_dirty USING btree (lease_until NULLS FIRST, pending_since);


--
-- Name: idx_life_episodes_day_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_life_episodes_day_kind ON public.life_episodes USING btree (tz_id, local_day DESC, kind);


--
-- Name: idx_mail_info_order_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mail_info_order_ref ON public.mail_info USING btree (order_ref) WHERE (order_ref <> ''::text);


--
-- Name: idx_map_match_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_map_match_cache_expires ON public.map_match_cache USING btree (expires_at) WHERE (expires_at IS NOT NULL);


--
-- Name: idx_mission_slices_active_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mission_slices_active_item ON public.mission_slices USING btree (active_item_id) WHERE (active_item_id IS NOT NULL);


--
-- Name: idx_mission_slices_deliverable; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mission_slices_deliverable ON public.mission_slices USING btree (deliverable_id) WHERE (deliverable_id IS NOT NULL);


--
-- Name: idx_mission_slices_status_project; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_mission_slices_status_project ON public.mission_slices USING btree (status, mission_key);


--
-- Name: idx_missions_concern_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_missions_concern_key ON public.missions USING btree (concern_key) WHERE (concern_key <> ''::text);


--
-- Name: idx_missions_open_fingerprint; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_missions_open_fingerprint ON public.missions USING btree (project, fingerprint) WHERE ((fingerprint <> ''::text) AND (status = ANY (ARRAY['active'::text, 'paused'::text, 'blocked'::text, 'reopened'::text])));


--
-- Name: idx_missions_source_triage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_missions_source_triage ON public.missions USING btree (source_kind, triage_state, updated_at DESC);


--
-- Name: idx_missions_status_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_missions_status_updated ON public.missions USING btree (status, updated_at DESC);


--
-- Name: idx_music_art_stories_song; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_art_stories_song ON public.music_art_stories USING btree (song_id, orientation, created_at DESC);


--
-- Name: idx_music_art_stories_work; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_art_stories_work ON public.music_art_stories USING btree (atelier_work_id);


--
-- Name: idx_music_art_story_scenes_ver; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_art_story_scenes_ver ON public.music_art_story_scenes USING btree (atelier_version_id);


--
-- Name: idx_music_audio_features_calm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_audio_features_calm ON public.music_audio_features USING btree (calm);


--
-- Name: idx_music_audio_features_energy; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_audio_features_energy ON public.music_audio_features USING btree (energy);


--
-- Name: idx_music_audio_features_ver; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_audio_features_ver ON public.music_audio_features USING btree (model, version);


--
-- Name: idx_music_rec_picks_owner_batch_song; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_music_rec_picks_owner_batch_song ON public.music_rec_picks USING btree (owner, batch, song_id);


--
-- Name: idx_nijika_inbox_bridge_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_nijika_inbox_bridge_claim ON public.nijika_inbox USING btree ((
CASE task_kind
    WHEN 'user_chat'::text THEN 1
    WHEN 'hand_callback'::text THEN 2
    WHEN 'agent_note'::text THEN 3
    WHEN 'scheduled_job'::text THEN 4
    WHEN 'offline_sync'::text THEN 5
    ELSE 9
END), id) WHERE ((bridge_status = 'pending'::text) AND (task_kind <> 'legacy'::text));


--
-- Name: idx_nijika_inbox_claimed_boot; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_nijika_inbox_claimed_boot ON public.nijika_inbox USING btree (claimed_by_boot) WHERE ((bridge_status = 'claimed'::text) AND (claimed_by_boot IS NOT NULL));


--
-- Name: idx_nijika_inbox_claimed_lease; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_nijika_inbox_claimed_lease ON public.nijika_inbox USING btree (lease_expires_at) WHERE (bridge_status = 'claimed'::text);


--
-- Name: idx_nijika_inbox_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_nijika_inbox_run_id ON public.nijika_inbox USING btree (run_id) WHERE (run_id IS NOT NULL);


--
-- Name: idx_nijika_inbox_steer_followup_of; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_nijika_inbox_steer_followup_of ON public.nijika_inbox USING btree (steer_followup_of) WHERE (steer_followup_of IS NOT NULL);


--
-- Name: idx_person_contacts_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_person_contacts_email ON public.person_contacts USING btree (lower(email));


--
-- Name: idx_personal_resources_status_cat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_personal_resources_status_cat ON public.personal_resources USING btree (status, category, priority, slug);


--
-- Name: idx_photo_ocr_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_photo_ocr_day ON public.photo_ocr_notes USING btree (local_day DESC) WHERE (revoked_at IS NULL);


--
-- Name: idx_portrait_embeddings_model; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portrait_embeddings_model ON public.portrait_embeddings USING btree (model);


--
-- Name: idx_push_deliveries_dedupe; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_push_deliveries_dedupe ON public.push_deliveries USING btree (dedupe_key) WHERE (dedupe_key <> ''::text);


--
-- Name: idx_push_deliveries_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_push_deliveries_due ON public.push_deliveries USING btree (status, next_attempt_at) WHERE (status = ANY (ARRAY['pending'::text, 'retry'::text]));


--
-- Name: idx_push_endpoints_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_push_endpoints_active ON public.push_endpoints USING btree (active, token_kind, device_kind);


--
-- Name: idx_recording_sessions_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_recording_sessions_day ON public.recording_sessions USING btree (on_date DESC, started_at);


--
-- Name: idx_review_analysis_items_date_dim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_review_analysis_items_date_dim ON public.review_analysis_items USING btree (on_date DESC, dimension);


--
-- Name: idx_review_analysis_items_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_review_analysis_items_session ON public.review_analysis_items USING btree (session_id);


--
-- Name: idx_sanctuary_creations_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sanctuary_creations_kind ON public.sanctuary_creations USING btree (kind);


--
-- Name: idx_sanctuary_creations_pinned; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sanctuary_creations_pinned ON public.sanctuary_creations USING btree (pinned, updated_at DESC);


--
-- Name: idx_sanctuary_kv_creation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sanctuary_kv_creation ON public.sanctuary_kv USING btree (creation_id);


--
-- Name: idx_sanctuary_versions_creation; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sanctuary_versions_creation ON public.sanctuary_versions USING btree (creation_id, version DESC);


--
-- Name: idx_shield_events_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_shield_events_occurred ON public.shield_events USING btree (occurred_at DESC);


--
-- Name: idx_shield_events_queue; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_shield_events_queue ON public.shield_events USING btree (disposition, window_until) WHERE (disposition = 'queued'::text);


--
-- Name: idx_shop_orders_sold_on; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_shop_orders_sold_on ON public.shop_orders USING btree (sold_on DESC);


--
-- Name: idx_site_message_states_conv_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_site_message_states_conv_id ON public.site_message_states USING btree (platform, conversation_id) WHERE (conversation_id <> ''::text);


--
-- Name: idx_site_message_states_post_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_site_message_states_post_ref ON public.site_message_states USING btree (platform, post_ref) WHERE (post_ref <> ''::text);


--
-- Name: idx_space_friction_status_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_space_friction_status_updated ON public.space_friction_signals USING btree (status, updated_at DESC);


--
-- Name: idx_speaker_aliases_person; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_speaker_aliases_person ON public.speaker_aliases USING btree (person_id) WHERE (person_id IS NOT NULL);


--
-- Name: idx_sub_mail_links_sub; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sub_mail_links_sub ON public.subscription_mail_links USING btree (subscription_id, created_at DESC);


--
-- Name: idx_t3_activity_occurred; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_t3_activity_occurred ON public.t3_activity_events USING btree (occurred_at DESC);


--
-- Name: idx_t3_activity_thread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_t3_activity_thread ON public.t3_activity_events USING btree (environment_id, thread_id, occurred_at DESC);


--
-- Name: idx_t3_threads_project_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_t3_threads_project_updated ON public.t3_threads USING btree (project, updated_at DESC);


--
-- Name: idx_t3_threads_status_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_t3_threads_status_updated ON public.t3_threads USING btree (status, settled, archived, updated_at DESC);


--
-- Name: idx_task_approval_grants_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_approval_grants_active ON public.task_approval_grants USING btree (fingerprint, expires_at) WHERE (revoked_at IS NULL);


--
-- Name: idx_task_approval_resumes_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_approval_resumes_claim ON public.task_approval_resumes USING btree (status, lease_until, id);


--
-- Name: idx_task_approval_resumes_thread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_approval_resumes_thread ON public.task_approval_resumes USING btree (task_thread_id, origin_generation, id DESC);


--
-- Name: idx_task_artifact_evidence_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_artifact_evidence_source ON public.task_artifact_evidence USING btree (task_thread_id, task_generation, source_ref) WHERE (source_ref <> ''::text);


--
-- Name: idx_task_artifact_evidence_thread_gen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_artifact_evidence_thread_gen ON public.task_artifact_evidence USING btree (task_thread_id, task_generation, id);


--
-- Name: idx_task_artifact_evidence_thread_gen_src; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_task_artifact_evidence_thread_gen_src ON public.task_artifact_evidence USING btree (task_thread_id, task_generation, source_ref) WHERE (source_ref <> ''::text);


--
-- Name: idx_task_event_triggers_claim; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_event_triggers_claim ON public.task_event_triggers USING btree (status, lease_until, id);


--
-- Name: idx_task_event_triggers_kind_admitted; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_event_triggers_kind_admitted ON public.task_event_triggers USING btree (trigger_kind, admitted_at DESC) WHERE (admitted_at IS NOT NULL);


--
-- Name: idx_task_event_triggers_quota_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_event_triggers_quota_day ON public.task_event_triggers USING btree (quota_day_jst) WHERE (quota_day_jst <> ''::text);


--
-- Name: idx_task_executions_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_executions_active ON public.task_executions USING btree (execution_status, last_observed_at) WHERE (execution_status = ANY (ARRAY['starting'::text, 'running'::text, 'waiting_user'::text, 'reconciling'::text, 'stopping'::text]));


--
-- Name: idx_task_executions_effective_gen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_executions_effective_gen ON public.task_executions USING btree (task_thread_id, effective_generation, id);


--
-- Name: idx_task_executions_thread_gen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_executions_thread_gen ON public.task_executions USING btree (task_thread_id, task_generation, id DESC);


--
-- Name: idx_task_executions_workshop_root; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_executions_workshop_root ON public.task_executions USING btree (workshop_root_id) WHERE (workshop_root_id <> ''::text);


--
-- Name: idx_task_executions_workshop_thread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_executions_workshop_thread ON public.task_executions USING btree (workshop_thread_id) WHERE (workshop_thread_id <> ''::text);


--
-- Name: idx_task_receipts_parent_msg; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_receipts_parent_msg ON public.task_receipts USING btree (parent_message_id, id DESC) WHERE (parent_message_id IS NOT NULL);


--
-- Name: idx_task_receipts_terminal_once; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_task_receipts_terminal_once ON public.task_receipts USING btree (task_thread_id, task_generation) WHERE (receipt_kind = ANY (ARRAY['done'::text, 'failed'::text, 'stopped'::text]));


--
-- Name: idx_task_turns_thread_gen; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_turns_thread_gen ON public.task_turns USING btree (task_thread_id, task_generation, id DESC);


--
-- Name: idx_task_turns_thread_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_task_turns_thread_run ON public.task_turns USING btree (task_thread_id, run_id) WHERE (run_id IS NOT NULL);


--
-- Name: idx_transactions_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_transactions_occurred_at ON public.transactions USING btree (occurred_at DESC) WHERE (occurred_at IS NOT NULL);


--
-- Name: idx_transit_taps_tapped_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_transit_taps_tapped_at ON public.transit_taps USING btree (tapped_at);


--
-- Name: idx_voice_asr_jobs_drive; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_voice_asr_jobs_drive ON public.voice_asr_jobs USING btree (drive_file_id) WHERE (drive_file_id <> ''::text);


--
-- Name: idx_voice_asr_jobs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_voice_asr_jobs_status ON public.voice_asr_jobs USING btree (status, retry_after, started_at);


--
-- Name: idx_watch_bookmarks_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watch_bookmarks_day ON public.watch_bookmarks USING btree (local_day DESC);


--
-- Name: idx_wishes_status_last_attempt; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_wishes_status_last_attempt ON public.wishes USING btree (status, last_attempt_at NULLS FIRST) WHERE (status = 'watching'::text);


--
-- Name: idx_wishes_status_updated; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_wishes_status_updated ON public.wishes USING btree (status, updated_at DESC);


--
-- Name: idx_workshop_start_receipts_rpc_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_workshop_start_receipts_rpc_id ON public.workshop_start_receipts USING btree (rpc_id) WHERE (rpc_id <> ''::text);


--
-- Name: interactions_person_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX interactions_person_idx ON public.interactions USING btree (person_id, on_date DESC);


--
-- Name: inventory_live_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX inventory_live_idx ON public.inventory USING btree (source, kind) WHERE (gone_at IS NULL);


--
-- Name: journal_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX journal_date_idx ON public.journal USING btree (on_date DESC);


--
-- Name: journal_origin_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX journal_origin_idx ON public.journal USING btree (origin) WHERE (origin <> ''::text);


--
-- Name: journal_talk_day; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX journal_talk_day ON public.journal USING btree (on_date) WHERE (source = 'talk'::text);


--
-- Name: kettu_studio_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX kettu_studio_active ON public.api_keys USING btree (name) WHERE ((revoked_at IS NULL) AND ('kettu_studio'::text = ANY (scopes)));


--
-- Name: lesson_log_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX lesson_log_at ON public.lesson_log USING btree (created_at DESC);


--
-- Name: lesson_outcomes_evidence; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX lesson_outcomes_evidence ON public.lesson_outcomes USING btree (lesson_key, evidence_kind, evidence_id) WHERE (evidence_kind <> ''::text);


--
-- Name: lesson_outcomes_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX lesson_outcomes_key_idx ON public.lesson_outcomes USING btree (lesson_key, created_at DESC);


--
-- Name: life_events_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX life_events_date_idx ON public.life_events USING btree (on_date DESC);


--
-- Name: life_events_origin_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX life_events_origin_idx ON public.life_events USING btree (origin) WHERE (origin <> ''::text);


--
-- Name: life_events_title_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX life_events_title_trgm ON public.life_events USING gin (title public.gin_trgm_ops);


--
-- Name: loop_cards_state_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX loop_cards_state_idx ON public.loop_cards USING btree (state, id DESC);


--
-- Name: machine_samples_node_time_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX machine_samples_node_time_idx ON public.machine_samples USING btree (node_id, sampled_at DESC);


--
-- Name: mail_info_recv_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_info_recv_idx ON public.mail_info USING btree (received_at DESC);


--
-- Name: mail_info_todo_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_info_todo_idx ON public.mail_info USING btree (due) WHERE (needs_action AND (done_at IS NULL));


--
-- Name: mail_messages_box_received_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_messages_box_received_idx ON public.mail_messages USING btree (box, received_at DESC) WHERE (box <> 'trash'::text);


--
-- Name: mail_messages_msgid_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_messages_msgid_idx ON public.mail_messages USING btree (msgid) WHERE (msgid <> ''::text);


--
-- Name: mail_messages_search_tokens_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_messages_search_tokens_gin ON public.mail_messages USING gin (search_tokens);


--
-- Name: mail_messages_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_messages_status_idx ON public.mail_messages USING btree (status, received_at);


--
-- Name: mail_outbox_queued_due_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_outbox_queued_due_idx ON public.mail_outbox USING btree (send_after) WHERE (status = 'queued'::text);


--
-- Name: mail_outbox_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_outbox_status_idx ON public.mail_outbox USING btree (status, created_at DESC);


--
-- Name: mail_sender_routes_route_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_sender_routes_route_idx ON public.mail_sender_routes USING btree (route, updated_at DESC);


--
-- Name: mail_threads_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_threads_domain_idx ON public.mail_threads USING btree (sender_domain, latest_received_at DESC);


--
-- Name: mail_threads_inbox_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_threads_inbox_idx ON public.mail_threads USING btree (box, latest_received_at DESC);


--
-- Name: mail_threads_lane_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_threads_lane_idx ON public.mail_threads USING btree (lane, box, latest_received_at DESC);


--
-- Name: mail_threads_snooze_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_threads_snooze_idx ON public.mail_threads USING btree (snoozed_until) WHERE (snoozed_until IS NOT NULL);


--
-- Name: mail_threads_waiting_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mail_threads_waiting_idx ON public.mail_threads USING btree (waiting_reply_due) WHERE (waiting_reply_due IS NOT NULL);


--
-- Name: mailbox_list_cache_fetched_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX mailbox_list_cache_fetched_idx ON public.mailbox_list_cache USING btree (fetched_at DESC);


--
-- Name: model_calls_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX model_calls_at ON public.model_calls USING btree (at);


--
-- Name: model_calls_source_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX model_calls_source_at ON public.model_calls USING btree (source, at);


--
-- Name: music_brought_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_brought_day ON public.music_brought USING btree (owner, day);


--
-- Name: music_cover_cache_expires_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_cover_cache_expires_idx ON public.music_cover_cache USING btree (expires_at);


--
-- Name: music_lore_ext_cache_kind_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_lore_ext_cache_kind_idx ON public.music_lore_ext_cache USING btree (kind, fetched_at DESC);


--
-- Name: music_lyrics_cache_expires_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_lyrics_cache_expires_idx ON public.music_lyrics_cache USING btree (expires_at);


--
-- Name: music_lyrics_offset_source_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_lyrics_offset_source_idx ON public.music_lyrics_offset USING btree (source, updated_at DESC);


--
-- Name: music_playlist_waits_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_playlist_waits_open ON public.music_playlist_waits USING btree (owner, status) WHERE (status = ANY (ARRAY['waiting'::text, 'failed'::text]));


--
-- Name: music_plays_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_plays_owner_time ON public.music_plays USING btree (owner, started_at DESC);


--
-- Name: music_plays_rec_batch_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_plays_rec_batch_idx ON public.music_plays USING btree (owner, rec_batch) WHERE (rec_batch <> ''::text);


--
-- Name: music_rec_picks_owner_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_rec_picks_owner_time ON public.music_rec_picks USING btree (owner, created_at DESC);


--
-- Name: music_ref_image_cache_artist_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_ref_image_cache_artist_idx ON public.music_ref_image_cache USING btree (artist_hint, last_used_at DESC);


--
-- Name: music_song_art_album_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_song_art_album_idx ON public.music_song_art USING btree (album_id, variant) WHERE (album_id <> ''::text);


--
-- Name: music_song_art_blob_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_song_art_blob_key_idx ON public.music_song_art USING btree (blob_key) WHERE (blob_key IS NOT NULL);


--
-- Name: music_song_art_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_song_art_created_idx ON public.music_song_art USING btree (created_at);


--
-- Name: music_song_notes_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_song_notes_key ON public.music_song_notes USING btree (owner, song_key, created_at DESC);


--
-- Name: music_song_notes_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX music_song_notes_time ON public.music_song_notes USING btree (owner, created_at DESC);


--
-- Name: nenrin_closed_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nenrin_closed_at_idx ON public.nenrin_closed USING btree (closed_at);


--
-- Name: nijika_drawings_blob_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nijika_drawings_blob_key_idx ON public.nijika_drawings USING btree (blob_key) WHERE (blob_key IS NOT NULL);


--
-- Name: nijika_drawings_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nijika_drawings_created ON public.nijika_drawings USING btree (created_at DESC);


--
-- Name: nijika_inbox_persona_pending_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nijika_inbox_persona_pending_idx ON public.nijika_inbox USING btree (persona_id, bridge_status) WHERE (persona_id <> 'nijika'::text);


--
-- Name: nijika_inner_kind_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nijika_inner_kind_at ON public.nijika_inner USING btree (kind, created_at DESC) WHERE active;


--
-- Name: nijika_inner_one_active_feel; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX nijika_inner_one_active_feel ON public.nijika_inner USING btree (kind) WHERE (active AND (kind = 'feel'::text));


--
-- Name: nijika_inner_one_active_view_about; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX nijika_inner_one_active_view_about ON public.nijika_inner USING btree (about) WHERE (active AND (kind = 'view'::text));


--
-- Name: nijika_offers_kind_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX nijika_offers_kind_time ON public.nijika_offers USING btree (owner, kind, shown_at DESC);


--
-- Name: oauth_tokens_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX oauth_tokens_family ON public.oauth_tokens USING btree (family);


--
-- Name: oauth_tokens_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX oauth_tokens_key ON public.oauth_tokens USING btree (key_id);


--
-- Name: ops_health_open_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ops_health_open_idx ON public.ops_health USING btree (open_since) WHERE (open_since IS NOT NULL);


--
-- Name: people_name_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX people_name_trgm ON public.people USING gin (name public.gin_trgm_ops);


--
-- Name: people_origin_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX people_origin_idx ON public.people USING btree (origin) WHERE (origin <> ''::text);


--
-- Name: persona_callback_receipts_persona_status_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX persona_callback_receipts_persona_status_idx ON public.persona_callback_receipts USING btree (persona_id, status, created_at);


--
-- Name: photo_assets_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX photo_assets_day_idx ON public.photo_assets USING btree (on_date) WHERE (NOT trashed);


--
-- Name: place_visits_day_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX place_visits_day_idx ON public.place_visits USING btree (on_date, arrived_at);


--
-- Name: portrait_items_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX portrait_items_status ON public.portrait_items USING btree (status, seen_at);


--
-- Name: private_ai_active_name; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX private_ai_active_name ON public.api_keys USING btree (name) WHERE ((revoked_at IS NULL) AND ('private_ai'::text = ANY (scopes)));


--
-- Name: private_ai_inbox; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX private_ai_inbox ON public.private_ai_letters USING btree (recipient_id, id);


--
-- Name: private_ai_owner_request; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX private_ai_owner_request ON public.private_ai_letters USING btree (request_id) WHERE (sender_id IS NULL);


--
-- Name: proactivity_reach_decisions_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX proactivity_reach_decisions_at_idx ON public.proactivity_reach_decisions USING btree (created_at DESC);


--
-- Name: proactivity_reach_decisions_msg_uidx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX proactivity_reach_decisions_msg_uidx ON public.proactivity_reach_decisions USING btree (message_id) WHERE ((message_id IS NOT NULL) AND (decision = 'sent'::text));


--
-- Name: proactivity_reach_decisions_source_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX proactivity_reach_decisions_source_at_idx ON public.proactivity_reach_decisions USING btree (source, created_at DESC);


--
-- Name: probe_history_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX probe_history_at_idx ON public.probe_history USING btree (at);


--
-- Name: quotas_live_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX quotas_live_idx ON public.quotas USING btree (service) WHERE (NOT archived);


--
-- Name: relayed_consent_uses_consent_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX relayed_consent_uses_consent_idx ON public.relayed_consent_uses USING btree (consent_id, created_at DESC);


--
-- Name: relayed_consents_actor_msg_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX relayed_consents_actor_msg_idx ON public.relayed_consents USING btree (relayer_actor, source_message_id);


--
-- Name: relayed_consents_confirm_item_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX relayed_consents_confirm_item_idx ON public.relayed_consents USING btree (confirm_item_id) WHERE (confirm_item_id IS NOT NULL);


--
-- Name: relayed_consents_status_created_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX relayed_consents_status_created_idx ON public.relayed_consents USING btree (status, created_at DESC);


--
-- Name: review_runs_session_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX review_runs_session_idx ON public.review_runs USING btree (session_key, kind, id DESC);


--
-- Name: row_history_at_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX row_history_at_idx ON public.row_history USING btree (at);


--
-- Name: row_history_row_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX row_history_row_idx ON public.row_history USING btree (tbl, row_id, id DESC);


--
-- Name: screen_hourly_cache_kind_hour_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX screen_hourly_cache_kind_hour_idx ON public.screen_hourly_cache USING btree (kind, hour_utc DESC);


--
-- Name: search_tokens_index_gin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX search_tokens_index_gin ON public.search_tokens_index USING gin (tokens);


--
-- Name: search_tokens_index_kind_time_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX search_tokens_index_kind_time_idx ON public.search_tokens_index USING btree (entity_kind, occurred_at DESC);


--
-- Name: search_tokens_index_truncated_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX search_tokens_index_truncated_idx ON public.search_tokens_index USING btree (entity_kind, occurred_at DESC) WHERE truncated;


--
-- Name: sessions_expires_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX sessions_expires_idx ON public.sessions USING btree (expires_at);


--
-- Name: shield_events_dedupe_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX shield_events_dedupe_key_idx ON public.shield_events USING btree (dedupe_key, id DESC) WHERE (dedupe_key <> ''::text);


--
-- Name: shield_events_matter_key_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX shield_events_matter_key_idx ON public.shield_events USING btree (matter_key, id DESC) WHERE (matter_key <> ''::text);


--
-- Name: space_commands_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX space_commands_pending ON public.space_commands USING btree (session_id, id) WHERE (status = 'pending'::text);


--
-- Name: space_sessions_live; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX space_sessions_live ON public.space_sessions USING btree (owner, surface, updated_at DESC) WHERE enabled;


--
-- Name: together_talks_open; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX together_talks_open ON public.together_talks USING btree (state) WHERE (state <> 'done'::text);


--
-- Name: together_talks_started_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX together_talks_started_at ON public.together_talks USING btree (started_at DESC);


--
-- Name: transactions_book_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX transactions_book_idx ON public.transactions USING btree (book, on_date DESC);


--
-- Name: transactions_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX transactions_date_idx ON public.transactions USING btree (on_date DESC, id DESC);


--
-- Name: transactions_dup_of_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX transactions_dup_of_idx ON public.transactions USING btree (dup_of) WHERE (dup_of IS NOT NULL);


--
-- Name: transactions_ext_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX transactions_ext_id_idx ON public.transactions USING btree (source, ext_id) WHERE (ext_id <> ''::text);


--
-- Name: transactions_merchant_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX transactions_merchant_trgm ON public.transactions USING gin (merchant public.gin_trgm_ops);


--
-- Name: transactions_person_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX transactions_person_idx ON public.transactions USING btree (person_id) WHERE (person_id IS NOT NULL);


--
-- Name: uq_book_bookmarks_book_cfi; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_book_bookmarks_book_cfi ON public.book_bookmarks USING btree (book_id, cfi);


--
-- Name: uq_book_compile_jobs_open; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_book_compile_jobs_open ON public.book_compile_jobs USING btree (book_id, chapter_index, stage) WHERE (state = ANY (ARRAY['queued'::text, 'running'::text]));


--
-- Name: uq_cognitive_observations_idem; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_cognitive_observations_idem ON public.cognitive_observations USING btree (idempotency_key) WHERE (idempotency_key IS NOT NULL);


--
-- Name: viewer_sessions_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX viewer_sessions_name ON public.viewer_sessions USING btree (name);


--
-- Name: voice_marks_print_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX voice_marks_print_idx ON public.voice_marks USING btree (voiceprint_id) WHERE (voiceprint_id IS NOT NULL);


--
-- Name: wechat_sessions_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX wechat_sessions_date_idx ON public.wechat_sessions USING btree (on_date DESC, started_at DESC);


--
-- Name: wechat_sessions_talker_date_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX wechat_sessions_talker_date_idx ON public.wechat_sessions USING btree (talker_id, on_date DESC, started_at DESC);


--
-- Name: workshop_artifacts_project_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX workshop_artifacts_project_idx ON public.workshop_artifacts USING btree (project, updated_at DESC);


--
-- Name: workshop_artifacts_updated_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX workshop_artifacts_updated_idx ON public.workshop_artifacts USING btree (updated_at DESC);


--
-- Name: events events_notify; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER events_notify AFTER INSERT OR UPDATE OF status ON public.events FOR EACH ROW EXECUTE FUNCTION public.events_notify();


--
-- Name: goals goal_sync_revision; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER goal_sync_revision BEFORE UPDATE ON public.goals FOR EACH ROW EXECUTE FUNCTION public.bump_goal_sync_revision();


--
-- Name: quotas quotas_checked; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER quotas_checked BEFORE UPDATE OF remaining, total, resets_on ON public.quotas FOR EACH ROW EXECUTE FUNCTION public.quotas_touch_checked();


--
-- Name: transactions transactions_book_sync; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER transactions_book_sync BEFORE INSERT OR UPDATE ON public.transactions FOR EACH ROW EXECUTE FUNCTION public.transactions_book_sync();


--
-- Name: journal trg_journal_rag_embeddings_invalidate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_journal_rag_embeddings_invalidate AFTER UPDATE OF body, tags ON public.journal FOR EACH ROW EXECUTE FUNCTION public.hakoniwa_invalidate_journal_rag_embeddings();


--
-- Name: manual_subscriptions trg_manual_subscriptions_anchor_day; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_manual_subscriptions_anchor_day BEFORE INSERT OR UPDATE ON public.manual_subscriptions FOR EACH ROW EXECUTE FUNCTION public.sync_manual_subscription_anchor_day();


--
-- Name: portrait_items trg_portrait_embeddings_invalidate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_portrait_embeddings_invalidate AFTER UPDATE OF text, status, share, facet, quotes ON public.portrait_items FOR EACH ROW EXECUTE FUNCTION public.hakoniwa_invalidate_portrait_embeddings();


--
-- Name: accounts trg_search_wm_inv_accounts; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_accounts AFTER INSERT OR DELETE OR UPDATE ON public.accounts FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('accounts');


--
-- Name: balance_snapshots trg_search_wm_inv_balance_snapshots; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_balance_snapshots AFTER INSERT OR DELETE OR UPDATE ON public.balance_snapshots FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('balance_snapshots');


--
-- Name: budgets trg_search_wm_inv_budgets; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_budgets AFTER INSERT OR DELETE OR UPDATE ON public.budgets FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('budgets');


--
-- Name: conclusions trg_search_wm_inv_conclusions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_conclusions AFTER INSERT OR DELETE OR UPDATE ON public.conclusions FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('conclusions');


--
-- Name: devices trg_search_wm_inv_devices; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_devices AFTER INSERT OR DELETE OR UPDATE ON public.devices FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('devices');


--
-- Name: documents trg_search_wm_inv_documents; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_documents AFTER INSERT OR DELETE OR UPDATE ON public.documents FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('documents');


--
-- Name: excerpts trg_search_wm_inv_excerpts; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_excerpts AFTER INSERT OR DELETE OR UPDATE ON public.excerpts FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('excerpts');


--
-- Name: goal_logs trg_search_wm_inv_goal_logs; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_goal_logs AFTER INSERT OR DELETE OR UPDATE ON public.goal_logs FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('goal_logs');


--
-- Name: goals trg_search_wm_inv_goals; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_goals AFTER INSERT OR DELETE OR UPDATE ON public.goals FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('goals');


--
-- Name: health_metrics trg_search_wm_inv_health_metrics; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_health_metrics AFTER INSERT OR DELETE OR UPDATE ON public.health_metrics FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('health_metrics');


--
-- Name: health_records trg_search_wm_inv_health_records; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_health_records AFTER INSERT OR DELETE OR UPDATE ON public.health_records FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('health_records');


--
-- Name: interactions trg_search_wm_inv_interactions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_interactions AFTER INSERT OR DELETE OR UPDATE ON public.interactions FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('interactions');


--
-- Name: journal trg_search_wm_inv_journal; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_journal AFTER INSERT OR DELETE OR UPDATE ON public.journal FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('journal');


--
-- Name: life_events trg_search_wm_inv_life_events; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_life_events AFTER INSERT OR DELETE OR UPDATE ON public.life_events FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('life_events');


--
-- Name: manual_subscriptions trg_search_wm_inv_manual_subscriptions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_manual_subscriptions AFTER INSERT OR DELETE OR UPDATE ON public.manual_subscriptions FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('manual_subscriptions');


--
-- Name: people trg_search_wm_inv_people; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_people AFTER INSERT OR DELETE OR UPDATE ON public.people FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('people');


--
-- Name: promises trg_search_wm_inv_promises; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_promises AFTER INSERT OR DELETE OR UPDATE ON public.promises FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('promises');


--
-- Name: quotas trg_search_wm_inv_quotas; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_quotas AFTER INSERT OR DELETE OR UPDATE ON public.quotas FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('quotas');


--
-- Name: transactions trg_search_wm_inv_transactions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_transactions AFTER INSERT OR DELETE OR UPDATE ON public.transactions FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('transactions');


--
-- Name: wechat_chats trg_search_wm_inv_wechat_chats; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_wechat_chats AFTER INSERT OR DELETE OR UPDATE OF display_name, remark ON public.wechat_chats FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('wechat_sessions');


--
-- Name: wechat_sessions trg_search_wm_inv_wechat_sessions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_search_wm_inv_wechat_sessions AFTER INSERT OR DELETE OR UPDATE ON public.wechat_sessions FOR EACH STATEMENT EXECUTE FUNCTION public.hakoniwa_invalidate_search_watermark('wechat_sessions');


--
-- Name: day_recordings voice_chunks_on_recording_delete; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER voice_chunks_on_recording_delete AFTER DELETE ON public.day_recordings FOR EACH ROW EXECUTE FUNCTION public.voice_chunks_on_recording_delete();


--
-- Name: atelier_images atelier_images_gallery_media_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_images
    ADD CONSTRAINT atelier_images_gallery_media_id_fkey FOREIGN KEY (gallery_media_id) REFERENCES public.gallery_media(id) ON DELETE SET NULL;


--
-- Name: atelier_images atelier_images_version_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_images
    ADD CONSTRAINT atelier_images_version_id_fkey FOREIGN KEY (version_id) REFERENCES public.atelier_versions(id) ON DELETE CASCADE;


--
-- Name: atelier_jobs atelier_jobs_last_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_jobs
    ADD CONSTRAINT atelier_jobs_last_image_id_fkey FOREIGN KEY (last_image_id) REFERENCES public.atelier_images(id) ON DELETE SET NULL;


--
-- Name: atelier_jobs atelier_jobs_version_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_jobs
    ADD CONSTRAINT atelier_jobs_version_id_fkey FOREIGN KEY (version_id) REFERENCES public.atelier_versions(id) ON DELETE CASCADE;


--
-- Name: atelier_versions atelier_versions_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_versions
    ADD CONSTRAINT atelier_versions_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.atelier_versions(id) ON DELETE SET NULL;


--
-- Name: atelier_versions atelier_versions_work_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.atelier_versions
    ADD CONSTRAINT atelier_versions_work_id_fkey FOREIGN KEY (work_id) REFERENCES public.atelier_works(id) ON DELETE CASCADE;


--
-- Name: auth_challenges auth_challenges_invite_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_challenges
    ADD CONSTRAINT auth_challenges_invite_id_fkey FOREIGN KEY (invite_id) REFERENCES public.invites(id);


--
-- Name: balance_snapshots balance_snapshots_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.balance_snapshots
    ADD CONSTRAINT balance_snapshots_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.accounts(id) ON DELETE CASCADE;


--
-- Name: book_bookmarks book_bookmarks_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_bookmarks
    ADD CONSTRAINT book_bookmarks_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_chapter_artifacts book_chapter_artifacts_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chapter_artifacts
    ADD CONSTRAINT book_chapter_artifacts_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_compilations book_compilations_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_compilations
    ADD CONSTRAINT book_compilations_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_compile_jobs book_compile_jobs_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_compile_jobs
    ADD CONSTRAINT book_compile_jobs_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_highlights book_highlights_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_highlights
    ADD CONSTRAINT book_highlights_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_read_coverage book_read_coverage_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_read_coverage
    ADD CONSTRAINT book_read_coverage_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_reading_sessions book_reading_sessions_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_reading_sessions
    ADD CONSTRAINT book_reading_sessions_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: book_reading_state book_reading_state_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_reading_state
    ADD CONSTRAINT book_reading_state_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE CASCADE;


--
-- Name: briefs briefs_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.briefs
    ADD CONSTRAINT briefs_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id) ON DELETE SET NULL;


--
-- Name: butler_chat_items butler_chat_items_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_chat_items
    ADD CONSTRAINT butler_chat_items_item_id_fkey FOREIGN KEY (item_id) REFERENCES public.butler_items(id) ON DELETE CASCADE;


--
-- Name: butler_chat_items butler_chat_items_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_chat_items
    ADD CONSTRAINT butler_chat_items_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id) ON DELETE CASCADE;


--
-- Name: butler_items butler_items_parent_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_items
    ADD CONSTRAINT butler_items_parent_item_id_fkey FOREIGN KEY (parent_item_id) REFERENCES public.butler_items(id) ON DELETE SET NULL;


--
-- Name: butler_items butler_items_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_items
    ADD CONSTRAINT butler_items_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id) ON DELETE SET NULL;


--
-- Name: butler_runs butler_runs_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.butler_runs
    ADD CONSTRAINT butler_runs_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.butler_runs(id) ON DELETE SET NULL;


--
-- Name: charges charges_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.charges
    ADD CONSTRAINT charges_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.mail_messages(id) ON DELETE SET NULL;


--
-- Name: charges charges_subscription_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.charges
    ADD CONSTRAINT charges_subscription_id_fkey FOREIGN KEY (subscription_id) REFERENCES public.manual_subscriptions(id) ON DELETE SET NULL;


--
-- Name: chat_message_marks chat_message_marks_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_message_marks
    ADD CONSTRAINT chat_message_marks_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.chat_messages(id) ON DELETE CASCADE;


--
-- Name: chat_messages chat_messages_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.chat_messages(id) ON DELETE CASCADE;


--
-- Name: chat_messages chat_messages_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id) ON DELETE SET NULL;


--
-- Name: chat_messages chat_messages_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: chat_threads chat_threads_parent_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads
    ADD CONSTRAINT chat_threads_parent_message_id_fkey FOREIGN KEY (parent_message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: chat_threads chat_threads_parent_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads
    ADD CONSTRAINT chat_threads_parent_thread_id_fkey FOREIGN KEY (parent_thread_id) REFERENCES public.chat_threads(id) ON DELETE SET NULL;


--
-- Name: chat_threads chat_threads_task_active_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_threads
    ADD CONSTRAINT chat_threads_task_active_message_id_fkey FOREIGN KEY (task_active_message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: cognitive_observations cognitive_observations_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cognitive_observations
    ADD CONSTRAINT cognitive_observations_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.book_downloads(id) ON DELETE SET NULL;


--
-- Name: concerns concerns_tell_thread_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.concerns
    ADD CONSTRAINT concerns_tell_thread_fkey FOREIGN KEY (tell_thread) REFERENCES public.chat_threads(id) ON DELETE SET NULL;


--
-- Name: event_people event_people_event_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_people
    ADD CONSTRAINT event_people_event_id_fkey FOREIGN KEY (event_id) REFERENCES public.life_events(id) ON DELETE CASCADE;


--
-- Name: event_people event_people_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.event_people
    ADD CONSTRAINT event_people_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE CASCADE;


--
-- Name: fanear_notes fanear_notes_delivery_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.fanear_notes
    ADD CONSTRAINT fanear_notes_delivery_id_fkey FOREIGN KEY (delivery_id) REFERENCES public.fanear_deliveries(id) ON DELETE SET NULL;


--
-- Name: gdrive_transfer_items gdrive_transfer_items_job_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.gdrive_transfer_items
    ADD CONSTRAINT gdrive_transfer_items_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.gdrive_transfer_jobs(job_id) ON DELETE CASCADE;


--
-- Name: goal_logs goal_logs_goal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_logs
    ADD CONSTRAINT goal_logs_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES public.goals(id) ON DELETE CASCADE;


--
-- Name: goal_observations goal_observations_goal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_observations
    ADD CONSTRAINT goal_observations_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES public.goals(id) ON DELETE CASCADE;


--
-- Name: goal_steps goal_steps_goal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.goal_steps
    ADD CONSTRAINT goal_steps_goal_id_fkey FOREIGN KEY (goal_id) REFERENCES public.goals(id) ON DELETE CASCADE;


--
-- Name: growth_pairs growth_pairs_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_pairs
    ADD CONSTRAINT growth_pairs_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: hand_reports hand_reports_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_reports
    ADD CONSTRAINT hand_reports_item_id_fkey FOREIGN KEY (item_id) REFERENCES public.butler_items(id) ON DELETE CASCADE;


--
-- Name: hand_run_events hand_run_events_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hand_run_events
    ADD CONSTRAINT hand_run_events_item_id_fkey FOREIGN KEY (item_id) REFERENCES public.butler_items(id) ON DELETE CASCADE;


--
-- Name: heart_beats heart_beats_concern_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.heart_beats
    ADD CONSTRAINT heart_beats_concern_id_fkey FOREIGN KEY (concern_id) REFERENCES public.concerns(id) ON DELETE SET NULL;


--
-- Name: her_reach_log her_reach_log_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.her_reach_log
    ADD CONSTRAINT her_reach_log_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: interactions interactions_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.interactions
    ADD CONSTRAINT interactions_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE CASCADE;


--
-- Name: journal_embeddings journal_embeddings_journal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_embeddings
    ADD CONSTRAINT journal_embeddings_journal_id_fkey FOREIGN KEY (journal_id) REFERENCES public.journal(id) ON DELETE CASCADE;


--
-- Name: journal_rag_embeddings journal_rag_embeddings_journal_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.journal_rag_embeddings
    ADD CONSTRAINT journal_rag_embeddings_journal_id_fkey FOREIGN KEY (journal_id) REFERENCES public.journal(id) ON DELETE CASCADE;


--
-- Name: lesson_outcomes lesson_outcomes_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lesson_outcomes
    ADD CONSTRAINT lesson_outcomes_item_id_fkey FOREIGN KEY (item_id) REFERENCES public.butler_items(id) ON DELETE SET NULL;


--
-- Name: mail_info mail_info_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_info
    ADD CONSTRAINT mail_info_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.mail_messages(id) ON DELETE CASCADE;


--
-- Name: mail_messages mail_messages_account_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mail_messages
    ADD CONSTRAINT mail_messages_account_fkey FOREIGN KEY (account) REFERENCES public.mail_accounts(email) ON DELETE CASCADE;


--
-- Name: mailbox_list_cache mailbox_list_cache_account_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mailbox_list_cache
    ADD CONSTRAINT mailbox_list_cache_account_fkey FOREIGN KEY (account) REFERENCES public.mail_accounts(email) ON DELETE CASCADE;


--
-- Name: mission_slices mission_slices_active_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices
    ADD CONSTRAINT mission_slices_active_item_id_fkey FOREIGN KEY (active_item_id) REFERENCES public.butler_items(id) ON DELETE SET NULL;


--
-- Name: mission_slices mission_slices_deliverable_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices
    ADD CONSTRAINT mission_slices_deliverable_id_fkey FOREIGN KEY (deliverable_id) REFERENCES public.dev_deliverables(id) ON DELETE SET NULL;


--
-- Name: mission_slices mission_slices_mission_key_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mission_slices
    ADD CONSTRAINT mission_slices_mission_key_fkey FOREIGN KEY (mission_key) REFERENCES public.missions(mission_key) ON DELETE CASCADE;


--
-- Name: music_art_stories music_art_stories_anchor_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_stories
    ADD CONSTRAINT music_art_stories_anchor_image_id_fkey FOREIGN KEY (anchor_image_id) REFERENCES public.atelier_images(id) ON DELETE SET NULL;


--
-- Name: music_art_stories music_art_stories_atelier_work_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_stories
    ADD CONSTRAINT music_art_stories_atelier_work_id_fkey FOREIGN KEY (atelier_work_id) REFERENCES public.atelier_works(id) ON DELETE SET NULL;


--
-- Name: music_art_stories music_art_stories_parent_story_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_stories
    ADD CONSTRAINT music_art_stories_parent_story_id_fkey FOREIGN KEY (parent_story_id) REFERENCES public.music_art_stories(id) ON DELETE SET NULL;


--
-- Name: music_art_story_scenes music_art_story_scenes_atelier_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes
    ADD CONSTRAINT music_art_story_scenes_atelier_image_id_fkey FOREIGN KEY (atelier_image_id) REFERENCES public.atelier_images(id) ON DELETE SET NULL;


--
-- Name: music_art_story_scenes music_art_story_scenes_atelier_version_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes
    ADD CONSTRAINT music_art_story_scenes_atelier_version_id_fkey FOREIGN KEY (atelier_version_id) REFERENCES public.atelier_versions(id) ON DELETE SET NULL;


--
-- Name: music_art_story_scenes music_art_story_scenes_story_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_art_story_scenes
    ADD CONSTRAINT music_art_story_scenes_story_id_fkey FOREIGN KEY (story_id) REFERENCES public.music_art_stories(id) ON DELETE CASCADE;


--
-- Name: music_commands music_commands_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_commands
    ADD CONSTRAINT music_commands_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id);


--
-- Name: music_commands music_commands_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_commands
    ADD CONSTRAINT music_commands_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.music_sessions(id) ON DELETE CASCADE;


--
-- Name: music_ref_image_cache music_ref_image_cache_atelier_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_ref_image_cache
    ADD CONSTRAINT music_ref_image_cache_atelier_image_id_fkey FOREIGN KEY (atelier_image_id) REFERENCES public.atelier_images(id) ON DELETE CASCADE;


--
-- Name: music_song_art music_song_art_gallery_media_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art
    ADD CONSTRAINT music_song_art_gallery_media_id_fkey FOREIGN KEY (gallery_media_id) REFERENCES public.gallery_media(id) ON DELETE SET NULL;


--
-- Name: music_song_art_song_prefs music_song_art_song_prefs_cover_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art_song_prefs
    ADD CONSTRAINT music_song_art_song_prefs_cover_image_id_fkey FOREIGN KEY (cover_image_id) REFERENCES public.atelier_images(id) ON DELETE SET NULL;


--
-- Name: music_song_art_song_prefs music_song_art_song_prefs_portrait_cover_image_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.music_song_art_song_prefs
    ADD CONSTRAINT music_song_art_song_prefs_portrait_cover_image_id_fkey FOREIGN KEY (portrait_cover_image_id) REFERENCES public.atelier_images(id) ON DELETE SET NULL;


--
-- Name: nijika_inbox nijika_inbox_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inbox
    ADD CONSTRAINT nijika_inbox_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id) ON DELETE SET NULL;


--
-- Name: nijika_inbox nijika_inbox_steer_followup_of_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nijika_inbox
    ADD CONSTRAINT nijika_inbox_steer_followup_of_fkey FOREIGN KEY (steer_followup_of) REFERENCES public.nijika_inbox(id) ON DELETE SET NULL;


--
-- Name: oauth_auth_codes oauth_auth_codes_key_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_auth_codes
    ADD CONSTRAINT oauth_auth_codes_key_id_fkey FOREIGN KEY (key_id) REFERENCES public.api_keys(id) ON DELETE CASCADE;


--
-- Name: oauth_auth_codes oauth_auth_codes_oauth_client_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_auth_codes
    ADD CONSTRAINT oauth_auth_codes_oauth_client_id_fkey FOREIGN KEY (oauth_client_id) REFERENCES public.oauth_clients(client_id) ON DELETE CASCADE;


--
-- Name: oauth_tokens oauth_tokens_key_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_tokens
    ADD CONSTRAINT oauth_tokens_key_id_fkey FOREIGN KEY (key_id) REFERENCES public.api_keys(id) ON DELETE CASCADE;


--
-- Name: oauth_tokens oauth_tokens_oauth_client_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.oauth_tokens
    ADD CONSTRAINT oauth_tokens_oauth_client_id_fkey FOREIGN KEY (oauth_client_id) REFERENCES public.oauth_clients(client_id) ON DELETE CASCADE;


--
-- Name: person_contacts person_contacts_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.person_contacts
    ADD CONSTRAINT person_contacts_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE CASCADE;


--
-- Name: persona_callback_receipts persona_callback_receipts_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_callback_receipts
    ADD CONSTRAINT persona_callback_receipts_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: persona_cards persona_cards_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.persona_cards
    ADD CONSTRAINT persona_cards_thread_id_fkey FOREIGN KEY (thread_id) REFERENCES public.chat_threads(id);


--
-- Name: portrait_embeddings portrait_embeddings_portrait_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portrait_embeddings
    ADD CONSTRAINT portrait_embeddings_portrait_id_fkey FOREIGN KEY (portrait_id) REFERENCES public.portrait_items(id) ON DELETE CASCADE;


--
-- Name: portrait_items portrait_items_corrects_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portrait_items
    ADD CONSTRAINT portrait_items_corrects_id_fkey FOREIGN KEY (corrects_id) REFERENCES public.portrait_items(id);


--
-- Name: private_ai_letters private_ai_letters_recipient_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_recipient_id_fkey FOREIGN KEY (recipient_id) REFERENCES public.api_keys(id);


--
-- Name: private_ai_letters private_ai_letters_reply_to_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_reply_to_fkey FOREIGN KEY (reply_to) REFERENCES public.private_ai_letters(id);


--
-- Name: private_ai_letters private_ai_letters_sender_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.private_ai_letters
    ADD CONSTRAINT private_ai_letters_sender_id_fkey FOREIGN KEY (sender_id) REFERENCES public.api_keys(id);


--
-- Name: proactivity_reach_decisions proactivity_reach_decisions_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.proactivity_reach_decisions
    ADD CONSTRAINT proactivity_reach_decisions_message_id_fkey FOREIGN KEY (message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: promises promises_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.promises
    ADD CONSTRAINT promises_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE CASCADE;


--
-- Name: push_deliveries push_deliveries_endpoint_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_deliveries
    ADD CONSTRAINT push_deliveries_endpoint_id_fkey FOREIGN KEY (endpoint_id) REFERENCES public.push_endpoints(id) ON DELETE CASCADE;


--
-- Name: recording_sentences recording_sentences_chunk_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.recording_sentences
    ADD CONSTRAINT recording_sentences_chunk_id_fkey FOREIGN KEY (chunk_id) REFERENCES public.day_recordings(client_id) ON DELETE CASCADE;


--
-- Name: relayed_consent_uses relayed_consent_uses_consent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consent_uses
    ADD CONSTRAINT relayed_consent_uses_consent_id_fkey FOREIGN KEY (consent_id) REFERENCES public.relayed_consents(id) ON DELETE CASCADE;


--
-- Name: relayed_consents relayed_consents_relayer_key_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.relayed_consents
    ADD CONSTRAINT relayed_consents_relayer_key_id_fkey FOREIGN KEY (relayer_key_id) REFERENCES public.api_keys(id) ON DELETE SET NULL;


--
-- Name: review_analysis_items review_analysis_items_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.review_analysis_items
    ADD CONSTRAINT review_analysis_items_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.recording_sessions(id) ON DELETE CASCADE;


--
-- Name: routines routines_tell_thread_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.routines
    ADD CONSTRAINT routines_tell_thread_fkey FOREIGN KEY (tell_thread) REFERENCES public.chat_threads(id) ON DELETE SET NULL;


--
-- Name: sanctuary_kv sanctuary_kv_creation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_kv
    ADD CONSTRAINT sanctuary_kv_creation_id_fkey FOREIGN KEY (creation_id) REFERENCES public.sanctuary_creations(id) ON DELETE CASCADE;


--
-- Name: sanctuary_versions sanctuary_versions_creation_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sanctuary_versions
    ADD CONSTRAINT sanctuary_versions_creation_id_fkey FOREIGN KEY (creation_id) REFERENCES public.sanctuary_creations(id) ON DELETE CASCADE;


--
-- Name: sessions sessions_passkey_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT sessions_passkey_id_fkey FOREIGN KEY (passkey_id) REFERENCES public.passkeys(id) ON DELETE CASCADE;


--
-- Name: space_commands space_commands_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_commands
    ADD CONSTRAINT space_commands_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.butler_runs(id);


--
-- Name: space_commands space_commands_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.space_commands
    ADD CONSTRAINT space_commands_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.space_sessions(id) ON DELETE CASCADE;


--
-- Name: speaker_aliases speaker_aliases_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.speaker_aliases
    ADD CONSTRAINT speaker_aliases_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE SET NULL;


--
-- Name: subscription_mail_links subscription_mail_links_subscription_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_mail_links
    ADD CONSTRAINT subscription_mail_links_subscription_id_fkey FOREIGN KEY (subscription_id) REFERENCES public.manual_subscriptions(id) ON DELETE CASCADE;


--
-- Name: task_approval_denials task_approval_denials_item_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_denials
    ADD CONSTRAINT task_approval_denials_item_id_fkey FOREIGN KEY (item_id) REFERENCES public.butler_items(id) ON DELETE SET NULL;


--
-- Name: task_approval_denials task_approval_denials_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_denials
    ADD CONSTRAINT task_approval_denials_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_approval_resumes task_approval_resumes_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_approval_resumes
    ADD CONSTRAINT task_approval_resumes_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_artifact_evidence task_artifact_evidence_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_artifact_evidence
    ADD CONSTRAINT task_artifact_evidence_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_event_triggers task_event_triggers_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_event_triggers
    ADD CONSTRAINT task_event_triggers_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE SET NULL;


--
-- Name: task_executions task_executions_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_executions
    ADD CONSTRAINT task_executions_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_receipts task_receipts_main_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts
    ADD CONSTRAINT task_receipts_main_thread_id_fkey FOREIGN KEY (main_thread_id) REFERENCES public.chat_threads(id) ON DELETE SET NULL;


--
-- Name: task_receipts task_receipts_parent_message_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts
    ADD CONSTRAINT task_receipts_parent_message_id_fkey FOREIGN KEY (parent_message_id) REFERENCES public.chat_messages(id) ON DELETE SET NULL;


--
-- Name: task_receipts task_receipts_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_receipts
    ADD CONSTRAINT task_receipts_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_tool_journal task_tool_journal_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_tool_journal
    ADD CONSTRAINT task_tool_journal_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: task_turns task_turns_task_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_turns
    ADD CONSTRAINT task_turns_task_thread_id_fkey FOREIGN KEY (task_thread_id) REFERENCES public.chat_threads(id) ON DELETE CASCADE;


--
-- Name: transactions transactions_account_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.accounts(id) ON DELETE SET NULL;


--
-- Name: transactions transactions_dup_of_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_dup_of_fkey FOREIGN KEY (dup_of) REFERENCES public.transactions(id) ON DELETE SET NULL;


--
-- Name: transactions transactions_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE SET NULL;


--
-- Name: voice_embeddings voice_embeddings_chunk_id_seq_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_embeddings
    ADD CONSTRAINT voice_embeddings_chunk_id_seq_fkey FOREIGN KEY (chunk_id, seq) REFERENCES public.recording_sentences(chunk_id, seq) ON DELETE CASCADE;


--
-- Name: voice_marks voice_marks_chunk_id_seq_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voice_marks
    ADD CONSTRAINT voice_marks_chunk_id_seq_fkey FOREIGN KEY (chunk_id, seq) REFERENCES public.recording_sentences(chunk_id, seq) ON DELETE CASCADE;


--
-- Name: voiceprints voiceprints_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.voiceprints
    ADD CONSTRAINT voiceprints_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE SET NULL;


--
-- Name: wechat_chats wechat_chats_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_chats
    ADD CONSTRAINT wechat_chats_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.people(id) ON DELETE SET NULL;


--
-- Name: wechat_sessions wechat_sessions_talker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.wechat_sessions
    ADD CONSTRAINT wechat_sessions_talker_id_fkey FOREIGN KEY (talker_id) REFERENCES public.wechat_chats(talker_id) ON DELETE CASCADE;


--
-- Name: workshop_artifact_versions workshop_artifact_versions_artifact_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.workshop_artifact_versions
    ADD CONSTRAINT workshop_artifact_versions_artifact_id_fkey FOREIGN KEY (artifact_id) REFERENCES public.workshop_artifacts(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--


