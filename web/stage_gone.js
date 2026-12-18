// The creation panel's stage when its work leaves: deleted in FreeVideo, or its file deleted outside it. The next work in
// the works column takes its place, else the stage is empty; a work whose file is missing is told apart from one the
// library did not read (a failed read, or one older than a read cut at its limit). The new page has the same rules in
// app/src/studio/stage/model.ts.
const day = video => /^FreeVideo\/(\d{4}-\d{2}-\d{2})\//.exec(video || '')?.[1] || '';

/** The work after `video` in the column's order, else the one before it, else null (an empty stage). `gone`: works
 *  that left already, still listed until the column reads the library again. */
export function nextAfterGone(rows, video, gone = new Set()) {
    const index = rows.filter(row => row?.video === video || !gone.has(row?.video)).findIndex(row => row?.video === video);
    const rest = rows.filter(row => row?.video && row.video !== video && !gone.has(row.video));
    if (!rest.length) return null;
    return index < 0 ? rest[0] : rest[Math.min(index, rest.length - 1)];
}

/** Whether a library read of at most `limit` works (newest first) shows that `video` is no longer there. */
export function missingFrom(rows, video, limit, failed) {
    if (failed || rows.some(row => row?.video === video)) return false;
    if (rows.length < limit) return true;
    const oldest = rows.map(row => day(row?.video)).filter(Boolean).sort()[0] || '';
    return Boolean(oldest) && day(video) > oldest;
}
