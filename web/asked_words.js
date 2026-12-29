// The question before a film or a long reshoot is stored as the service wrote it, in English, for the assistant to read
// too. The person reads it in the page's language; any other question (an assistant's own words) stays as it was written.
const START = /^Start shooting (?:"([^]*)"|the film) \((\d+) shots?\)\?$/;
const RESHOOT = /^Reshoot shot (\d+) of (?:"([^]*)"|the film)\?$/;

/** The words of a question as the page shows them; `t` is the page's own translator. */
export function askedWords(question, t) {
    const text = question || '', start = START.exec(text), again = !start && RESHOOT.exec(text);
    if (start) {
        const [, title, shots] = start, count = Number(shots);
        if (title === undefined) return count === 1 ? t('Start shooting the film ({count} shot)?', '开拍这部短片（{count} 个镜头）？', {count})
            : t('Start shooting the film ({count} shots)?', '开拍这部短片（{count} 个镜头）？', {count});
        return count === 1 ? t('Start shooting "{title}" ({count} shot)?', '开拍《{title}》（{count} 个镜头）？', {title, count})
            : t('Start shooting "{title}" ({count} shots)?', '开拍《{title}》（{count} 个镜头）？', {title, count});
    }
    if (again) {
        const [, number, title] = again;
        return title === undefined ? t('Reshoot shot {number} of the film?', '重拍这部短片的第 {number} 个镜头？', {number})
            : t('Reshoot shot {number} of "{title}"?', '重拍《{title}》的第 {number} 个镜头？', {number, title});
    }
    return text;
}
