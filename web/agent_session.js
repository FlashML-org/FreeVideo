// Page-only control authorization. The Agent bearer token never enters the page.
const sessions = new WeakMap();
/** Another device has no page session: its page's first script (access_proxy.py) puts the device's proof on every change,
 *  and each route says itself whether it answers other devices. The assistant's own (/v1) never do: there the refusal stands. */
const withoutSession = path => path.startsWith('/freevideo/agent/') && !path.startsWith('/freevideo/agent/v1');

export async function agentHeaders(api, path = '') {
    let pending = sessions.get(api);
    if (!pending) {
        pending = api.fetchApi('/freevideo/agent/session', {cache: 'no-store', credentials: 'same-origin'})
            .then(async response => {
                if (!response.ok) {
                    // The refusal keeps the engine's code (local_only, origin_forbidden, not_ready) so a control can say why.
                    const error = (await response.json().catch(() => null))?.error;
                    const refused = Object.assign(new Error('Agent page session unavailable'), {status: response.status,
                        ...(typeof error?.code === 'string' ? {code: error.code} : {}), ...(Array.isArray(error?.details) ? {details: error.details} : {})});
                    if (response.status === 403 && refused.code === 'local_only') return refused;       // stays so for this page
                    throw refused;
                }
                const value = await response.json();
                return {'X-FreeVideo-CSRF': value.csrf};
            });
        sessions.set(api, pending);
        pending.catch(() => sessions.delete(api));
    }
    const given = await pending;
    if (!(given instanceof Error)) return given;
    if (withoutSession(path)) return {};
    throw given;
}

// Status reads use the same page session, acquired only when the card opens.
export async function agentGet(api, path, options = {}) {
    for (let attempt = 0; ; attempt++) {
        const headers = await agentHeaders(api, path);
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
            headers: {'Content-Type': 'application/json', ...headers, ...await agentHeaders(api, path)},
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
            headers: {'Content-Type': 'application/octet-stream', ...await agentHeaders(api, path)}});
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

const JOBS = '/freevideo/agent/v1/jobs/';
// One job a page asked for, from its request to its end. `own` is the page's handle {job, cancelled}: `job` is the id
// once the engine has accepted it. A cancel pressed before that is kept and sent as soon as there is an id.
export async function cancelAgentJob(api, own) {
    own.cancelled = true;
    if (own.job) await agentPost(api, `${JOBS}${encodeURIComponent(own.job)}/cancel`, {}).catch(() => {});
}
export function acceptAgentJob(api, own, id) {
    own.job = id;
    if (own.cancelled) void cancelAgentJob(api, own);
}
// One read of a job, over a lost connection: a computer that slept, a network that dropped or FreeVideo starting again
// ends no job, so the page asks again every 2 s and gives up after `tries` in a row without an answer (about 2 minutes).
// Rejects with {code: 'missing'} for a job the engine does not know, and with what stood in the way when it gives up.
export async function readAgentJob(api, id, {wait = 25, tries = 60, stopped = () => false,
    pause = ms => new Promise(resolve => setTimeout(resolve, ms))} = {}) {
    for (let lost = 1; ; lost++) {
        let problem;
        try {
            const reply = await agentGet(api, `${JOBS}${encodeURIComponent(id)}?wait=${wait}`);
            if (reply.ok) return await reply.json();
            problem = Object.assign(new Error('http_' + reply.status), {code: reply.status === 404 ? 'missing' : 'http_' + reply.status});
        } catch (value) { problem = value; }
        if (problem?.code === 'missing' || lost >= tries || stopped()) throw problem;
        await pause(2000);
    }
}
