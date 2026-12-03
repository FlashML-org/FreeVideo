// Page-only control authorization. The Agent bearer token never enters the page.
const sessions = new WeakMap();
export async function agentHeaders(api) {
    let pending = sessions.get(api);
    if (!pending) {
        pending = api.fetchApi('/freevideo/agent/session', {cache: 'no-store', credentials: 'same-origin'})
            .then(async response => {
                if (!response.ok) {
                    // The refusal keeps the engine's code (local_only, origin_forbidden, not_ready) so a control can say why.
                    const error = (await response.json().catch(() => null))?.error;
                    throw Object.assign(new Error('Agent page session unavailable'), {status: response.status,
                        ...(typeof error?.code === 'string' ? {code: error.code} : {}), ...(Array.isArray(error?.details) ? {details: error.details} : {})});
                }
                const value = await response.json();
                return {'X-FreeVideo-CSRF': value.csrf};
            });
        sessions.set(api, pending);
        pending.catch(() => sessions.delete(api));
    }
    return pending;
}

// Status reads use the same page session, acquired only when the card opens.
export async function agentGet(api, path, options = {}) {
    for (let attempt = 0; ; attempt++) {
        const headers = await agentHeaders(api);
        options.signal?.throwIfAborted();
        const response = await api.fetchApi(path, {...options, cache: 'no-store', credentials: 'same-origin', headers});
        if (response.status !== 401 || attempt) return response;
        sessions.delete(api);
    }
}

// A restarted FreeVideo forgets page sessions, and one is also gone after its hours run out or when another copy
// on this computer replaced the cookie. Routes the page may drive without the token then answer 401 unauthorized
// (the page never sends one); the page-only routes answer 403 page_session_required.
async function forgotten(response) {
    if (response.status !== 401 && response.status !== 403) return false;
    const value = await response.clone().json().catch(() => null);
    return value?.error?.code === (response.status === 401 ? 'unauthorized' : 'page_session_required');
}

// A forgotten page session is fetched again once and the call repeated.
export async function agentPost(api, path, body) {
    return agentSend(api, 'POST', path, body);
}

export async function agentSend(api, method, path, body, headers = {}) {
    for (let attempt = 0; ; attempt++) {
        const response = await api.fetchApi(path, {method, credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', ...headers, ...await agentHeaders(api)},
            ...(body === undefined ? {} : {body: JSON.stringify(body)})});
        if (attempt || !await forgotten(response)) return response;
        sessions.delete(api);
    }
}

// UI actions retry once, including HTTP refusals. Callers keep the same
// idempotency id/body and show the result where the user clicked.
// Raw bytes (one picture) with the same page session and one retry after a restart.
export async function agentUpload(api, path, body, signal) {
    for (let attempt = 0; ; attempt++) {
        const response = await api.fetchApi(path, {method: 'POST', credentials: 'same-origin', signal, body,
            headers: {'Content-Type': 'application/octet-stream', ...await agentHeaders(api)}});
        if (attempt || !await forgotten(response)) return response;
        sessions.delete(api);
    }
}

// `failed` hears what each attempt threw (a lost connection, a refused page session), since a null answer alone cannot say.
export async function retryAgentPost(api, path, body, {retry = async () => body, accept = () => true, failed = () => {}} = {}) {
    for (let attempt = 0; attempt < 2; attempt++) {
        let response = null;
        try {
            response = await agentPost(api, path, body);
            if (response?.ok && await accept(response)) return response;
        } catch (value) { failed(value); /* Retry below, including an unreadable response body. */ }
        if (attempt) return response?.ok ? null : response;
        body = await retry(response);
        if (!body) return response;
    }
}
