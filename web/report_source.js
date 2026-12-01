// Which report the key under the video in Create downloads: the run's own, through its progress; a saved video's,
// fetched by the number its record carries; or none, and then there is no key. While a run is under way, a video picked
// from the list leaves the run's progress as it is, so that video's report is fetched by its own number.
export function reportSource({chosen = false, busy = false, token = null, runHasReport = false} = {}) {
    if (chosen && busy) return token ? {kind: 'saved', token} : null;
    return runHasReport ? {kind: 'run'} : null;
}
