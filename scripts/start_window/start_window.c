/* The small window a double click on FreeVideo's icon shows at once. (Windows)
 *
 * FreeVideo.exe unpacks itself and then starts Python and Qt, which takes seconds. The icon starts a small program (start.c) that
 * shows this and then starts FreeVideo.exe, so that something is on the screen before any of it.
 *
 *   opening   the name of the program, a line that moves and "Opening..."; after SLOW_MS another sentence in its place
 *   opened    the program's own window is drawn (it says so with FV_OPENED): hidden
 *   failed    the program ended before that: what happened, and keys to save the report and to report the problem
 *
 * It never takes the keyboard away while it says "Opening...". It is not shown where the program was started to do something without
 * a window (/S and every other option). A second double click on the same file finds this window by what it is called and by the
 * file's path: the first start is brought to the front, or its open window is asked to show itself, and the second one ends.
 *
 * The program speaks to it by the number in FREEVIDEO_START_WINDOW (freevideo_engine/start_window.py).
 */
#ifdef _WIN32

#ifndef UNICODE
#define UNICODE
#endif
#include <windows.h>
#include <windowsx.h>
#include <shellapi.h>
#include <shlobj.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#include "start_window.h"
#include "start_window_data.h"      /* the words in every language and the name as a picture, made by scripts/start_window.py */

#define KIND L"FreeVideoStart"
#define PATH_MARK L"FreeVideoPath"
#define FV_OPENED (WM_APP + 1)      /* from the program: its window is drawn */
#define FV_AGAIN (WM_APP + 2)       /* from a second start of the same file; 1: it may end */
#define FV_FAILED (WM_APP + 3)      /* from this process: the program ended with the code in wParam */
#define FV_END (WM_APP + 4)         /* from this process: close */
#define SAID_FAILURE 1              /* WM_COPYDATA: what was found (full, rights, missing or nothing), the file about it, where to report it, one in a line */
#define OWN_PAGES L"https://github.com/FlashML-org/FreeVideo/"
#define SAID_NAME 2                 /* WM_COPYDATA: the name the open launcher answers on */
#define SLOW_MS 15000
#define TICK 1
#define KEY_EXPORT 101
#define KEY_REPORT 102
#define KEY_RETRY 103
#define KEY_CLOSE IDCANCEL
#define KEYS 4

enum { OPENING, OPENED, ENDED };

static struct {
    HWND window, keys[KEYS];
    HANDLE thread, ready;
    int state, light, words, slow, still, away, square, saved, cause, lines, dpi, width, height, hover;
    ULONGLONG began, look, seen;     /* seen: since when FreeVideo's own window is there */
    HFONT font, bold;
    HBITMAP name;
    int name_width, name_height;
    wchar_t file[1024], address[1024], pipe[128];
} my;

static const int WIDE = 360, HIGH = 150, WIDE_FAILED = 400, HIGH_FAILED = 212, LINE = 20, MOST_LINES = 4;

static int px(int n) { return MulDiv(n, my.dpi, 96); }
static COLORREF paper(void) { return my.light ? RGB(0xfd, 0xfd, 0xfc) : RGB(0x16, 0x1e, 0x29); }
static COLORREF edge(void) { return my.light ? RGB(0xdd, 0xdc, 0xd7) : RGB(0x35, 0x40, 0x4e); }
static COLORREF ink(void) { return my.light ? RGB(0x1d, 0x1d, 0x1f) : RGB(0xe7, 0xed, 0xf7); }
static COLORREF quiet(void) { return my.light ? RGB(0x6e, 0x6e, 0x73) : RGB(0xa5, 0xb3, 0xc6); }
static COLORREF track(void) { return my.light ? RGB(228, 228, 227) : RGB(50, 57, 67); }       /* black 10 %, white 12 % on the paper */
static COLORREF bright(void) { return my.light ? RGB(0x17, 0x67, 0xdc) : RGB(0x6d, 0xb8, 0xfa); }
static COLORREF key_paper(void) { return my.light ? RGB(0xec, 0xeb, 0xe8) : RGB(0x21, 0x2a, 0x37); }
static int mixed(int a, int b, double part) { return (int)(a + (b - a) * part + .5); }
static COLORREF between(COLORREF a, COLORREF b, double part)
{
    return RGB(mixed(GetRValue(a), GetRValue(b), part), mixed(GetGValue(a), GetGValue(b), part), mixed(GetBValue(a), GetBValue(b), part));
}
static const wchar_t *word(int which) { return WORDS[my.words][which]; }

/* ---- what is asked of Windows ---- */

static int light_mode(void)
{
    DWORD value = 0, size = sizeof(value);
    return RegGetValueW(HKEY_CURRENT_USER, L"Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize", L"AppsUseLightTheme",
                        RRF_RT_REG_DWORD, NULL, &value, &size) == ERROR_SUCCESS && value == 1;
}

static void launcher_folder(wchar_t *folder, int room)
{
    if (!GetEnvironmentVariableW(L"FREEVIDEO_LAUNCHER_HOME", folder, room)) {
        wchar_t local[MAX_PATH * 2];
        if (!GetEnvironmentVariableW(L"LOCALAPPDATA", local, MAX_PATH * 2)) local[0] = 0;
        _snwprintf_s(folder, room, _TRUNCATE, L"%ls\\FreeVideo-launcher", local);
    }
}

/* The language chosen in FreeVideo (start-window.txt holds its tag), else the first of the system's there are words in. */
static int find_words(const wchar_t *tag)
{
    int i;
    for (i = 0; i < LANGUAGES; i++) if (!_wcsicmp(tag, TAGS[i])) return i;
    if (!_wcsnicmp(tag, L"zh", 2)) return find_words(wcsstr(tag, L"Hant") || wcsstr(tag, L"TW") || wcsstr(tag, L"HK") || wcsstr(tag, L"MO") ? L"zh-Hant" : L"zh-Hans");
    if (!_wcsnicmp(tag, L"pt", 2)) return find_words(L"pt-BR") ;
    for (i = 0; i < LANGUAGES; i++) if (!_wcsnicmp(tag, TAGS[i], 2)) return i;
    return -1;
}

static int language(void)
{
    wchar_t path[1024], tag[64] = L"", list[1024], *one;
    ULONG count = 0, size = 1024;
    HANDLE file;
    int found;
    launcher_folder(path, 980);
    wcscat_s(path, 1024, L"\\start-window.txt");
    file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    if (file != INVALID_HANDLE_VALUE) {
        char text[32] = "";
        DWORD got = 0, i;
        if (ReadFile(file, text, 31, &got, NULL))
            for (i = 0; i < got && text[i] > ' ' && text[i] < 127; i++) { tag[i] = text[i]; tag[i + 1] = 0; }
        CloseHandle(file);
    }
    if (tag[0] && (found = find_words(tag)) >= 0) return found;
    if (GetUserPreferredUILanguages(MUI_LANGUAGE_NAME, &count, list, &size))
        for (one = list; *one; one += wcslen(one) + 1) if ((found = find_words(one)) >= 0) return found;
    return find_words(L"en") < 0 ? 0 : find_words(L"en");
}

static HANDLE path_mark(void)
{
    wchar_t path[2048];
    unsigned long long hash = 1469598103934665603ULL;
    DWORD i, n = GetModuleFileNameW(NULL, path, 2048);
    CharLowerBuffW(path, n);
    for (i = 0; i < n; i++) { hash ^= path[i]; hash *= 1099511628211ULL; }
    return (HANDLE)(ULONG_PTR)(hash | 1);
}

/* ---- drawing ---- */

/* The name as a picture in the size this screen needs, out of the one large one: every point is the mean of those it covers. */
static void make_name(void)
{
    const unsigned char *from = my.light ? NAME_LIGHT : NAME_DARK;
    int wide = px(my.state == ENDED ? 120 : 180), high = px(my.state == ENDED ? 20 : 30), x, y, i, j, c;
    BITMAPINFO info = {{sizeof(BITMAPINFOHEADER), 0, 0, 1, 32, BI_RGB, 0, 0, 0, 0, 0}, {{0, 0, 0, 0}}};
    unsigned char *to = NULL;
    COLORREF under = paper();
    const int behind[3] = {GetBValue(under), GetGValue(under), GetRValue(under)};
    if (my.name) DeleteObject(my.name);
    info.bmiHeader.biWidth = wide;
    info.bmiHeader.biHeight = -high;
    my.name = CreateDIBSection(NULL, &info, DIB_RGB_COLORS, (void **)&to, NULL, 0);
    my.name_width = wide;
    my.name_height = high;
    if (!my.name || !to) return;
    for (y = 0; y < high; y++) for (x = 0; x < wide; x++) {
        int x0 = x * NAME_WIDTH / wide, x1 = (x + 1) * NAME_WIDTH / wide, y0 = y * NAME_HEIGHT / high, y1 = (y + 1) * NAME_HEIGHT / high;
        unsigned long sum[4] = {0, 0, 0, 0}, many;
        if (x1 <= x0) x1 = x0 + 1;
        if (y1 <= y0) y1 = y0 + 1;
        for (j = y0; j < y1; j++) for (i = x0; i < x1; i++) for (c = 0; c < 4; c++) sum[c] += from[(j * NAME_WIDTH + i) * 4 + c];
        many = (unsigned long)(x1 - x0) * (y1 - y0);
        for (c = 0; c < 3; c++) {       /* the colours are already multiplied by how much is covered */
            unsigned long value = sum[c] / many + behind[c] * (255 - sum[3] / many) / 255;
            to[(y * wide + x) * 4 + c] = (unsigned char)(value > 255 ? 255 : value);
        }
    }
}

static void make_fonts(void)
{
    LOGFONTW kind;
    ZeroMemory(&kind, sizeof(kind));
    kind.lfCharSet = DEFAULT_CHARSET;
    kind.lfQuality = CLEARTYPE_QUALITY;
    wcscpy_s(kind.lfFaceName, LF_FACESIZE, FACES[my.words]);
    if (my.font) DeleteObject(my.font);
    if (my.bold) DeleteObject(my.bold);
    kind.lfHeight = -px(13);
    my.font = CreateFontIndirectW(&kind);
    kind.lfHeight = -px(16);
    kind.lfWeight = FW_SEMIBOLD;
    my.bold = CreateFontIndirectW(&kind);
}

static void fill(HDC to, int x, int y, int wide, int high, COLORREF colour)
{
    RECT place = {x, y, x + wide, y + high};
    SetBkColor(to, colour);
    ExtTextOutW(to, 0, 0, ETO_OPAQUE, &place, L"", 0, NULL);
}

/* A sheet of points to draw on: GDI writes the words, everything round is drawn here with soft edges. */
typedef struct { HDC on; HBITMAP sheet; HGDIOBJ before; unsigned char *points; int wide, high; } Sheet;

static int open_sheet(Sheet *to, HDC like, int wide, int high)
{
    BITMAPINFO info = {{sizeof(BITMAPINFOHEADER), 0, 0, 1, 32, BI_RGB, 0, 0, 0, 0, 0}, {{0, 0, 0, 0}}};
    info.bmiHeader.biWidth = wide;
    info.bmiHeader.biHeight = -high;
    ZeroMemory(to, sizeof(*to));
    to->wide = wide;
    to->high = high;
    to->on = CreateCompatibleDC(like);
    to->sheet = CreateDIBSection(NULL, &info, DIB_RGB_COLORS, (void **)&to->points, NULL, 0);
    if (!to->on || !to->sheet) return 0;
    to->before = SelectObject(to->on, to->sheet);
    return 1;
}

static void close_sheet(Sheet *to)
{
    if (to->before) SelectObject(to->on, to->before);
    if (to->sheet) DeleteObject(to->sheet);
    if (to->on) DeleteDC(to->on);
}

static double root(double value)
{
    double guess = value > 1 ? value : 1;
    int i;
    for (i = 0; i < 24; i++) guess = (guess + value / guess) / 2;
    return value <= 0 ? 0 : guess;
}

static void dot(Sheet *to, int x, int y, COLORREF colour, double much)
{
    unsigned char *at;
    if (x < 0 || y < 0 || x >= to->wide || y >= to->high || much <= 0) return;
    if (much > 1) much = 1;
    at = to->points + (y * to->wide + x) * 4;
    at[0] = (unsigned char)mixed(at[0], GetBValue(colour), much);
    at[1] = (unsigned char)mixed(at[1], GetGValue(colour), much);
    at[2] = (unsigned char)mixed(at[2], GetRValue(colour), much);
}

/* A box with round corners. */
static void soft_box(Sheet *to, double left, double top, double right, double bottom, double round, COLORREF colour)
{
    int x, y;
    GdiFlush();
    for (y = (int)top - 1; y <= (int)bottom + 1; y++) for (x = (int)left - 1; x <= (int)right + 1; x++) {
        double cx = x + .5, cy = y + .5, dx = 0, dy = 0;
        if (cx < left + round) dx = left + round - cx; else if (cx > right - round) dx = cx - right + round;
        if (cy < top + round) dy = top + round - cy; else if (cy > bottom - round) dy = cy - bottom + round;
        dot(to, x, y, colour, round + .5 - root(dx * dx + dy * dy));
    }
}

/* One stroke of the cross. */
static void soft_line(Sheet *to, double x0, double y0, double x1, double y1, double thick, COLORREF colour)
{
    double dx = x1 - x0, dy = y1 - y0, whole = dx * dx + dy * dy;
    int x, y, top = (int)((y0 < y1 ? y0 : y1) - thick) - 1, bottom = (int)((y0 < y1 ? y1 : y0) + thick) + 1;
    GdiFlush();
    for (y = top; y <= bottom; y++) for (x = (int)(x0 - thick) - 1; x <= (int)(x1 + thick) + 1; x++) {
        double cx = x + .5 - x0, cy = y + .5 - y0, at = (cx * dx + cy * dy) / whole, ex, ey;
        at = at < 0 ? 0 : at > 1 ? 1 : at;
        ex = cx - at * dx;
        ey = cy - at * dy;
        dot(to, x, y, colour, thick / 2 + .5 - root(ex * ex + ey * ey));
    }
}

static RECT line_place(void)
{
    RECT place = {px(90), px(90), px(270), px(93)};
    return place;
}

/* Something goes on: a part of the line from the left to the right and back, slow at both ends. It says nothing of how much is done. */
static void draw_line(Sheet *to)
{
    RECT place = line_place();
    double wide = place.right - place.left, part = px(56), round = (place.bottom - place.top) / 2.0, at, from;
    ULONGLONG gone = GetTickCount64() - my.began;
    COLORREF colour = bright();
    if (my.still) {         /* the person turned moving things off in Windows */
        at = (double)(gone % 2000) / 1000;
        at = at > 1 ? 2 - at : at;
        colour = between(track(), colour, .4 + .6 * at);
        from = (wide - part) / 2;
    } else {
        at = (double)(gone % 2400) / 1200;
        at = at > 1 ? 2 - at : at;
        from = at * at * (3 - 2 * at) * (wide - part);
    }
    fill(to->on, place.left, place.top, (int)wide, place.bottom - place.top, paper());
    soft_box(to, place.left, place.top, place.right, place.bottom, round, track());
    soft_box(to, place.left + from, place.top, place.left + from + part, place.bottom, round, colour);
}

static int breaks_after(const wchar_t *at)
{
    static const wchar_t *const never_first = L"\xff0c\x3002\xff1b\xff1a\x3001\xff01\xff1f\x201d\xff09";
    if (at[1] == L' ') return 0;
    if (*at == L' ') return 1;
    return (*at >= 0x2e80 || at[1] >= 0x2e80) && at[1] && !wcschr(never_first, at[1]);
}

/* Writes (or, with `write` 0, only counts) the lines of a sentence. */
static int sentence(HDC on, const wchar_t *text, int x, int y, int wide, int write)
{
    int many = 0;
    while (*text && many < MOST_LINES) {
        int whole = (int)wcslen(text), fits = 0, take, end;
        SIZE size;
        GetTextExtentExPointW(on, text, whole, wide, &fits, NULL, &size);
        take = fits;
        if (take < whole) {
            while (take > 0 && !breaks_after(text + take - 1)) take--;
            if (!take) take = fits > 0 ? fits : 1;
        }
        for (end = take; end > 0 && text[end - 1] == L' '; end--) ;
        if (write) {
            RECT place = {x, y + many * px(LINE), x + wide, y + (many + 1) * px(LINE)};
            DrawTextW(on, text, end, &place, DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX | DT_NOCLIP);
        }
        text += take;
        many++;
    }
    return many;
}

static const wchar_t *why(void) { return word(my.cause); }

static void draw_name(HDC to, int x, int y)
{
    HDC picture = CreateCompatibleDC(to);
    HGDIOBJ before = SelectObject(picture, my.name);
    BitBlt(to, x, y, my.name_width, my.name_height, picture, 0, 0, SRCCOPY);
    SelectObject(picture, before);
    DeleteDC(picture);
}

static void draw(Sheet *to)
{
    RECT text;
    fill(to->on, 0, 0, my.width, my.height, paper());
    SetBkMode(to->on, TRANSPARENT);
    if (my.state != ENDED) {
        if (my.name) draw_name(to->on, (my.width - my.name_width) / 2, px(40));
        draw_line(to);
        SelectObject(to->on, my.font);
        SetTextColor(to->on, quiet());
        SetBkMode(to->on, TRANSPARENT);
        SetRect(&text, px(16), px(105), my.width - px(16), px(125));
        DrawTextW(to->on, word(my.slow ? SLOW : OPENING_WORD), -1, &text, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS);
    } else {
        if (my.name) draw_name(to->on, px(24), px(24));
        SelectObject(to->on, my.bold);
        SetTextColor(to->on, ink());
        SetRect(&text, px(24), px(63), my.width - px(24), px(87));
        DrawTextW(to->on, word(my.cause == ALONE ? DOWNLOAD : NOT_OPENED), -1, &text, DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX | DT_END_ELLIPSIS);
        SelectObject(to->on, my.font);
        SetTextColor(to->on, quiet());
        sentence(to->on, why(), px(24), px(92), my.width - px(48), 1);
    }
    if (my.square) {        /* Windows 10 gives it no edge */
        fill(to->on, 0, 0, my.width, 1, edge());
        fill(to->on, 0, my.height - 1, my.width, 1, edge());
        fill(to->on, 0, 0, 1, my.height, edge());
        fill(to->on, my.width - 1, 0, 1, my.height, edge());
    }
}

static void paint(HWND window)
{
    PAINTSTRUCT what;
    HDC to = BeginPaint(window, &what);
    Sheet sheet;
    if (open_sheet(&sheet, to, my.width, my.height)) {
        draw(&sheet);
        BitBlt(to, what.rcPaint.left, what.rcPaint.top, what.rcPaint.right - what.rcPaint.left, what.rcPaint.bottom - what.rcPaint.top,
               sheet.on, what.rcPaint.left, what.rcPaint.top, SRCCOPY);
    }
    close_sheet(&sheet);
    EndPaint(window, &what);
}

static void draw_key(const DRAWITEMSTRUCT *key)
{
    int wide = key->rcItem.right, high = key->rcItem.bottom, over = my.hover == (int)key->CtlID || (key->itemState & ODS_SELECTED);
    int seen = (key->itemState & ODS_FOCUS) && !(key->itemState & ODS_NOFOCUSRECT);
    COLORREF back = over ? between(key_paper(), ink(), .1) : key_paper();
    wchar_t text[128];
    Sheet to;
    if (open_sheet(&to, key->hDC, wide, high)) {
        fill(to.on, 0, 0, wide, high, paper());
        if (key->CtlID == KEY_CLOSE) {
            double middle = wide / 2.0, arm = px(5) + .5;
            if (over || seen) soft_box(&to, 0, 0, wide, high, px(8), seen ? bright() : back);
            if (seen) soft_box(&to, px(2), px(2), wide - px(2), high - px(2), px(6), paper());
            soft_line(&to, middle - arm, middle - arm, middle + arm, middle + arm, my.dpi / 72.0, over ? ink() : quiet());
            soft_line(&to, middle - arm, middle + arm, middle + arm, middle - arm, my.dpi / 72.0, over ? ink() : quiet());
        } else {
            soft_box(&to, 0, 0, wide, high, px(8), seen ? bright() : back);
            if (seen) soft_box(&to, px(2), px(2), wide - px(2), high - px(2), px(6), back);
            GetWindowTextW(key->hwndItem, text, 128);
            SelectObject(to.on, my.font);
            SetBkMode(to.on, TRANSPARENT);
            SetTextColor(to.on, ink());
            DrawTextW(to.on, text, -1, (RECT *)&key->rcItem, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_NOPREFIX);
        }
        BitBlt(key->hDC, 0, 0, wide, high, to.on, 0, 0, SRCCOPY);
    }
    close_sheet(&to);
}

/* ---- placing ---- */

static void place_window(UINT more)
{
    MONITORINFO screen = {sizeof(MONITORINFO), {0, 0, 0, 0}, {0, 0, 0, 0}, 0};
    const POINT first = {0, 0};
    RECT was;
    int x, y;
    if (IsWindowVisible(my.window) && GetWindowRect(my.window, &was)) {     /* it grows from its middle */
        x = (was.left + was.right) / 2;
        y = (was.top + was.bottom) / 2;
    } else {
        GetMonitorInfoW(MonitorFromPoint(first, MONITOR_DEFAULTTOPRIMARY), &screen);      /* the launcher's window comes up in the middle of the same one */
        x = (screen.rcWork.left + screen.rcWork.right) / 2;
        y = (screen.rcWork.top + screen.rcWork.bottom) / 2;
    }
    /* On top of what is open, and not for good: first above all, then an ordinary window again. Neither takes the keyboard. */
    SetWindowPos(my.window, HWND_TOPMOST, x - my.width / 2, y - my.height / 2, my.width, my.height, SWP_NOACTIVATE | more);
    SetWindowPos(my.window, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
}

static void measure(void)
{
    UINT (WINAPI *of_window)(HWND) = (UINT (WINAPI *)(HWND))(void *)GetProcAddress(GetModuleHandleW(L"user32"), "GetDpiForWindow");
    HDC screen;
    if (of_window) my.dpi = of_window(my.window);
    else { screen = GetDC(NULL); my.dpi = GetDeviceCaps(screen, LOGPIXELSX); ReleaseDC(NULL, screen); }
    if (!my.dpi) my.dpi = 96;
    make_fonts();
    make_name();
    my.width = px(my.state == ENDED ? WIDE_FAILED : WIDE);
    my.height = px(HIGH);
    if (my.state == ENDED) {
        HGDIOBJ before;
        screen = GetDC(my.window);
        before = SelectObject(screen, my.font);
        my.lines = sentence(screen, why(), 0, 0, my.width - px(48), 0);
        SelectObject(screen, before);
        ReleaseDC(my.window, screen);
        my.height = px(HIGH_FAILED) + (my.lines > 1 ? (my.lines - 1) * px(LINE) : 0);
    }
}

/* From the left to the right, as the Tab key goes. What can be put right is tried again; for the rest there is only telling us. */
static void place_keys(void)
{
    static const int ids[KEYS] = {KEY_RETRY, KEY_EXPORT, KEY_REPORT, KEY_CLOSE};
    const int texts[KEYS] = {RETRY_WORD, my.saved ? EXPORTED_WORD : EXPORT_WORD, my.cause == ALONE ? PAGE_WORD : REPORT_WORD, CLOSE_WORD};
    int i, right = my.width - px(24);
    HDC screen = GetDC(my.window);
    HGDIOBJ before = SelectObject(screen, my.font);
    for (i = KEYS - 1; i >= 0; i--) {
        int show = ids[i] == KEY_RETRY ? my.cause != OTHER && my.cause != ALONE : ids[i] == KEY_REPORT ? my.cause == OTHER || my.cause == ALONE : ids[i] == KEY_EXPORT ? my.file[0] != 0 && my.cause != ALONE : 1;
        SIZE size;
        if (!my.keys[i]) my.keys[i] = CreateWindowExW(0, L"BUTTON", L"", WS_CHILD | WS_TABSTOP | BS_OWNERDRAW, 0, 0, 1, 1, my.window, (HMENU)(INT_PTR)ids[i], NULL, NULL);
        SetWindowTextW(my.keys[i], word(texts[i]));
        if (ids[i] == KEY_CLOSE) {
            SetWindowPos(my.keys[i], NULL, my.width - px(12) - px(32), px(18), px(32), px(32), SWP_NOZORDER | SWP_NOACTIVATE | SWP_SHOWWINDOW);
            continue;
        }
        GetTextExtentPoint32W(screen, word(texts[i]), (int)wcslen(word(texts[i])), &size);
        size.cx += px(32);
        SetWindowPos(my.keys[i], NULL, right - size.cx, my.height - px(22) - px(34), size.cx, px(34), SWP_NOZORDER | SWP_NOACTIVATE | (show ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
        if (show) right -= size.cx + px(8);
    }
    SelectObject(screen, before);
    ReleaseDC(my.window, screen);
}

/* ---- what it does ---- */

static void show_failure(void)
{
    int i;
    my.state = ENDED;
    if (my.cause < FULL || my.cause > OTHER) my.cause = OTHER;
    KillTimer(my.window, TICK);
    SetWindowLongPtrW(my.window, GWL_EXSTYLE, (GetWindowLongPtrW(my.window, GWL_EXSTYLE) & ~(LONG_PTR)WS_EX_NOACTIVATE));
    measure();
    place_keys();
    place_window(SWP_SHOWWINDOW | SWP_FRAMECHANGED);
    InvalidateRect(my.window, NULL, FALSE);
    SetForegroundWindow(my.window);
    for (i = 0; i < KEYS; i++) if (GetWindowLongPtrW(my.keys[i], GWL_STYLE) & WS_VISIBLE) { SetFocus(my.keys[i]); break; }
}

/* The program ended by itself without a word of it: what is known is written down for the report. */
static void write_report(DWORD code)
{
    wchar_t path[1024];
    char text[3072];
    SYSTEMTIME now;
    DWORD wrote;
    HANDLE file;
    int n;
    launcher_folder(path, 980);
    CreateDirectoryW(path, NULL);
    wcscat_s(path, 1024, L"\\startup-error.txt");
    file = CreateFileW(path, GENERIC_WRITE, FILE_SHARE_READ, NULL, CREATE_ALWAYS, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) return;
    GetSystemTime(&now);
    n = _snprintf_s(text, sizeof(text), _TRUNCATE, "FreeVideo ended before its window opened.\r\nExit code: 0x%08lX\r\nAfter: %.1f s\r\nAt: %04d-%02d-%02dT%02d:%02d:%02dZ\r\n",
                    code, (GetTickCount64() - my.began) / 1000.0, now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute, now.wSecond);
    if (n > 0 && WriteFile(file, text, (DWORD)n, &wrote, NULL)) wcscpy_s(my.file, 1024, path);
    CloseHandle(file);
}

static void save_report(void)
{
    wchar_t *downloads = NULL, to[1024], ask[1200];
    if (SHGetKnownFolderPath(&FOLDERID_Downloads, 0, NULL, &downloads) == S_OK) {
        _snwprintf_s(to, 1024, _TRUNCATE, L"%ls\\FreeVideo-startup-error.txt", downloads);
        if (!CopyFileW(my.file, to, FALSE)) wcscpy_s(to, 1024, my.file);
    } else wcscpy_s(to, 1024, my.file);
    if (downloads) CoTaskMemFree(downloads);
    _snwprintf_s(ask, 1200, _TRUNCATE, L"/select,\"%ls\"", to);
    ShellExecuteW(NULL, L"open", L"explorer.exe", ask, NULL, SW_SHOWNORMAL);
    my.saved = 1;
    place_keys();
    InvalidateRect(my.window, NULL, FALSE);
}

/* The same file once more, as a double click. */
static void try_again(void)
{
    wchar_t path[2048];
    DWORD n = GetModuleFileNameW(NULL, path, 2048);
    RemovePropW(my.window, PATH_MARK);      /* that start is not to find this window */
    SetEnvironmentVariableW(L"PYINSTALLER_RESET_ENVIRONMENT", L"1");      /* nor to take itself for a part of this one */
    if (n && n < 2048) ShellExecuteW(NULL, L"open", path, NULL, NULL, SW_SHOWNORMAL);
    DestroyWindow(my.window);
}

/* Asks the launcher that is open to show its window, as another start of it does; whether it said that it will. */
static int ask_to_show(void)
{
    wchar_t path[200];
    char reply[16] = "";
    DWORD mode = 0, got = 0;
    ULONGLONG end = GetTickCount64() + 2000;
    HANDLE pipe;
    if (!my.pipe[0]) return 0;
    _snwprintf_s(path, 200, _TRUNCATE, L"\\\\.\\pipe\\%ls", my.pipe);
    pipe = CreateFileW(path, GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
    if (pipe == INVALID_HANDLE_VALUE) return 0;
    if (WriteFile(pipe, "show", 4, &mode, NULL))
        while (GetTickCount64() < end) {
            DWORD waits = 0;
            if (!PeekNamedPipe(pipe, NULL, 0, NULL, &waits, NULL)) break;
            if (waits) { ReadFile(pipe, reply, 15, &got, NULL); break; }
            Sleep(20);
        }
    CloseHandle(pipe);
    return got >= 2 && !strncmp(reply, "ok", 2);
}

/* Any program of this person can send the words below: only a page of FreeVideo's own is opened, and only a plain name is shown in a folder. */
static int own_page(const wchar_t *address)
{
    return !wcsncmp(address, OWN_PAGES, sizeof(OWN_PAGES) / sizeof(wchar_t) - 1);
}

static void take_said(const COPYDATASTRUCT *said)
{
    const wchar_t *text = (const wchar_t *)said->lpData;
    wchar_t found[1024] = L"";
    size_t many = said->cbData / sizeof(wchar_t), i, n = 0;
    wchar_t *into[3];
    int which = 0;
    if (!text) return;
    if (said->dwData == SAID_NAME) {
        for (i = 0; i < many && i < 127 && text[i]; i++) my.pipe[i] = text[i];
        my.pipe[i] = 0;
    } else if (said->dwData == SAID_FAILURE && my.state == OPENING) {
        into[0] = found; into[1] = my.file; into[2] = my.address;
        for (i = 0; i < many && text[i] && which < 3; i++) {
            if (text[i] == L'\n') { into[which++][n] = 0; n = 0; }
            else if (n < 1023) into[which][n++] = text[i];
        }
        if (which < 3) into[which][n] = 0;
        if (!own_page(my.address)) my.address[0] = 0;
        if (wcschr(my.file, L'"')) my.file[0] = 0;
        my.cause = !wcscmp(found, L"full") ? FULL : !wcscmp(found, L"rights") ? RIGHTS : !wcscmp(found, L"missing") ? MISSING : OTHER;
        show_failure();
    }
}

static LRESULT CALLBACK key_proc(HWND key, UINT what, WPARAM w, LPARAM l)
{
    WNDPROC usual = (WNDPROC)GetWindowLongPtrW(key, GWLP_USERDATA);
    if (what == WM_MOUSEMOVE && my.hover != GetDlgCtrlID(key)) {
        TRACKMOUSEEVENT track_it = {sizeof(track_it), TME_LEAVE, key, 0};
        my.hover = GetDlgCtrlID(key);
        TrackMouseEvent(&track_it);
        InvalidateRect(key, NULL, FALSE);
    } else if (what == WM_MOUSELEAVE) { my.hover = 0; InvalidateRect(key, NULL, FALSE); }
    return CallWindowProcW(usual, key, what, w, l);
}

/* A window of FreeVideo that is on the screen, of a process that began after this one. An earlier FreeVideo, to which a person went
 * back, does not say that its window is there. */
static BOOL CALLBACK is_opened(HWND window, LPARAM found)
{
    wchar_t kind[32] = L"", path[2048] = L"", *file;
    DWORD pid = 0, room = 2048;
    FILETIME own, other, end, in, out;
    HANDLE process;
    int is = 0;
    if (!IsWindowVisible(window) || !GetClassNameW(window, kind, 32) || wcsncmp(kind, L"Qt", 2)) return TRUE;
    GetWindowThreadProcessId(window, &pid);
    process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return TRUE;
    if (GetProcessTimes(process, &other, &end, &in, &out) && GetProcessTimes(GetCurrentProcess(), &own, &end, &in, &out) && CompareFileTime(&other, &own) > 0
        && QueryFullProcessImageNameW(process, 0, path, &room)) {
        file = wcsrchr(path, L'\\');
        is = file && !_wcsicmp(file + 1, L"FreeVideo.exe");
    }
    CloseHandle(process);
    if (is) *(int *)found = 1;
    return !is;
}

static LRESULT CALLBACK proc(HWND window, UINT what, WPARAM w, LPARAM l)
{
    switch (what) {
    case WM_PAINT: paint(window); return 0;
    case WM_ERASEBKGND: return 1;
    case WM_TIMER:
        if (!my.slow && GetTickCount64() - my.began >= SLOW_MS) { my.slow = 1; InvalidateRect(window, NULL, FALSE); }
        else { RECT place = line_place(); InvalidateRect(window, &place, FALSE); }
        if (my.state == OPENING && GetTickCount64() >= my.look) {
            int found = 0;
            my.look = GetTickCount64() + 500;
            EnumWindows(is_opened, (LPARAM)&found);
            if (!found) my.seen = 0;
            else if (!my.seen) my.seen = GetTickCount64();
            else if (GetTickCount64() - my.seen >= 1500) SendMessageW(window, FV_OPENED, 0, 0);      /* it had its time to be drawn, and to say so itself */
        }
        return 0;
    case WM_NCHITTEST: {        /* it may be moved out of the way */
        LRESULT part = DefWindowProcW(window, what, w, l);
        return part == HTCLIENT ? HTCAPTION : part;
    }
    case WM_MOUSEACTIVATE: return my.state == ENDED ? MA_ACTIVATE : MA_NOACTIVATE;
    case WM_DPICHANGED: measure(); if (my.state == ENDED) place_keys(); place_window(0); InvalidateRect(window, NULL, FALSE); return 0;
    case WM_DRAWITEM: draw_key((const DRAWITEMSTRUCT *)l); return TRUE;
    case WM_COPYDATA: take_said((const COPYDATASTRUCT *)l); return TRUE;
    case WM_COMMAND:
        if (LOWORD(w) == KEY_EXPORT) save_report();
        else if (LOWORD(w) == KEY_REPORT) ShellExecuteW(NULL, L"open", my.cause == ALONE ? RELEASES : my.address[0] ? my.address : ISSUES, NULL, NULL, SW_SHOWNORMAL);
        else if (LOWORD(w) == KEY_RETRY) try_again();
        else if (LOWORD(w) == KEY_CLOSE) DestroyWindow(window);
        return 0;
    case WM_CLOSE:              /* from the taskbar while it opens: out of the way; FreeVideo opens all the same */
        if (my.state == ENDED) DestroyWindow(window);
        else { my.away = 1; ShowWindow(window, SW_HIDE); }
        return 0;
    case FV_OPENED:
        if (my.state == OPENING) { my.state = OPENED; KillTimer(window, TICK); ShowWindow(window, SW_HIDE); }
        return 0;
    case FV_AGAIN:
        if (my.state == OPENED) return ask_to_show();
        if (my.state == OPENING) { my.away = 0; place_window(SWP_SHOWWINDOW); } else SetForegroundWindow(window);
        return 1;
    case FV_FAILED:
        if (my.state == OPENING) {
            write_report((DWORD)w);
            show_failure();
        } else if (my.state == OPENED) DestroyWindow(window);
        return 0;
    case FV_END: DestroyWindow(window); return 0;
    case WM_DESTROY: PostQuitMessage(0); return 0;
    }
    return DefWindowProcW(window, what, w, l);
}

static DWORD WINAPI run(void *nothing)
{
    WNDCLASSEXW kind;
    MSG message;
    HANDLE (WINAPI *aware)(HANDLE) = (HANDLE (WINAPI *)(HANDLE))(void *)GetProcAddress(GetModuleHandleW(L"user32"), "SetThreadDpiAwarenessContext");
    HMODULE dwm;
    HRESULT (WINAPI *identity)(PCWSTR) = (HRESULT (WINAPI *)(PCWSTR))(void *)GetProcAddress(GetModuleHandleW(L"shell32"), "SetCurrentProcessExplicitAppUserModelID");
    BOOL moves = TRUE;
    wchar_t path[2048];
    int i;
    (void)nothing;
    if (identity) identity(L"FlashML.FreeVideo.Launcher");      /* one button on the taskbar with the launcher's own window (windows_ux.py) */
    if (SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, &moves, 0)) my.still = !moves;
    if (aware && !aware((HANDLE)-4)) aware((HANDLE)-3);      /* sharp on every screen */
    my.light = light_mode();
    my.words = language();
    ZeroMemory(&kind, sizeof(kind));
    kind.cbSize = sizeof(kind);
    kind.style = CS_DROPSHADOW;
    kind.lpfnWndProc = proc;
    kind.hInstance = GetModuleHandleW(NULL);
    kind.lpszClassName = KIND;
    kind.hCursor = LoadCursorW(NULL, IDC_ARROW);
    if (GetModuleFileNameW(NULL, path, 2048)) ExtractIconExW(path, 0, &kind.hIcon, &kind.hIconSm, 1);
    RegisterClassExW(&kind);
    my.window = CreateWindowExW(WS_EX_NOACTIVATE | WS_EX_APPWINDOW, KIND, L"FreeVideo", WS_POPUP | WS_CLIPCHILDREN, 0, 0, 1, 1, NULL, NULL, kind.hInstance, NULL);
    if (!my.window) { SetEvent(my.ready); return 0; }
    SetPropW(my.window, PATH_MARK, path_mark());
    dwm = LoadLibraryExW(L"dwmapi.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (dwm) {
        HRESULT (WINAPI *set)(HWND, DWORD, LPCVOID, DWORD) = (HRESULT (WINAPI *)(HWND, DWORD, LPCVOID, DWORD))(void *)GetProcAddress(dwm, "DwmSetWindowAttribute");
        int round = 2;
        COLORREF colour = edge();
        /* round corners and the colour of the edge, Windows 11; an older one leaves both to this window */
        my.square = !set || FAILED(set(my.window, 33, &round, sizeof(round))) || FAILED(set(my.window, 34, &colour, sizeof(colour)));
    } else my.square = 1;
    measure();
    place_window(SWP_SHOWWINDOW);
    UpdateWindow(my.window);
    SetTimer(my.window, TICK, 16, NULL);
    SetEvent(my.ready);
    while (GetMessageW(&message, NULL, 0, 0) > 0) {
        for (i = 0; i < KEYS; i++) if (my.keys[i] && !GetWindowLongPtrW(my.keys[i], GWLP_USERDATA)) {
            SetWindowLongPtrW(my.keys[i], GWLP_USERDATA, GetWindowLongPtrW(my.keys[i], GWLP_WNDPROC));
            SetWindowLongPtrW(my.keys[i], GWLP_WNDPROC, (LONG_PTR)key_proc);
        }
        if (my.state == ENDED && IsDialogMessageW(my.window, &message)) continue;
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    my.window = NULL;
    return 0;
}

/* Whether a person started this to see its window: no option, or only a link to open. */
static int wanted(int argc, wchar_t **argv, int *link)
{
    STARTUPINFOW how;
    wchar_t off[4];
    int i;
    for (i = 1; i < argc; i++) {
        if (_wcsnicmp(argv[i], L"freevideo:", 10)) return 0;
        *link = 1;
    }
    how.cb = sizeof(how);
    GetStartupInfoW(&how);
    if ((how.dwFlags & STARTF_USESHOWWINDOW) && how.wShowWindow == SW_HIDE) return 0;
    return !GetEnvironmentVariableW(L"FREEVIDEO_NO_START_WINDOW", off, 4);
}

int fv_start_begin(int argc, wchar_t **argv)
{
    wchar_t number[32];
    HWND other = NULL;
    HANDLE mark = path_mark();
    int link = 0;
    SetEnvironmentVariableW(L"FREEVIDEO_START_WINDOW", NULL);
    if (!wanted(argc, argv, &link)) return 0;
    while ((other = FindWindowExW(NULL, other, KIND, NULL)) != NULL) {
        DWORD_PTR reply = 0;
        if (GetPropW(other, PATH_MARK) != mark || link) continue;
        AllowSetForegroundWindow(ASFW_ANY);         /* this start has the click: the window it asks for may come to the front */
        if (SendMessageTimeoutW(other, FV_AGAIN, 0, 0, SMTO_ABORTIFHUNG, 4000, &reply) && reply == 1) return 1;
    }
    my.began = GetTickCount64();
    my.ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    my.thread = CreateThread(NULL, 0, run, NULL, 0, NULL);
    if (!my.thread || !my.ready) return 0;
    WaitForSingleObject(my.ready, 2000);
    if (my.window) {
        _snwprintf_s(number, 32, _TRUNCATE, L"%llu", (unsigned long long)(ULONG_PTR)my.window);
        SetEnvironmentVariableW(L"FREEVIDEO_START_WINDOW", number);
    }
    return 0;
}

int fv_start_waits(void) { return my.thread && my.state == OPENING; }

/* Nothing is left on the drive FreeVideo.exe unpacks to, now that it ended without a window: that is the reason. */
static int drive_full(void)
{
    wchar_t folder[MAX_PATH + 1], drive[8] = L"";
    ULARGE_INTEGER left;
    GetEnvironmentVariableW(L"SystemDrive", drive, 8);
    return GetTempPathW(MAX_PATH + 1, folder) && !_wcsnicmp(folder, drive, 2) && GetDiskFreeSpaceExW(folder, &left, NULL, NULL) && left.QuadPart < 16u << 20;
}

void fv_start_end(int code, int why)
{
    HWND window = my.window;
    if (!my.thread) return;
    if (code && my.state == OPENING) my.cause = why == FV_MISSING ? MISSING : why == FV_ALONE ? ALONE : drive_full() ? FULL : my.cause;
    if (window) PostMessageW(window, !code && my.state != ENDED ? FV_END : FV_FAILED, (WPARAM)(DWORD)code, 0);
    WaitForSingleObject(my.thread, INFINITE);       /* a failure stays until the person closes it */
    CloseHandle(my.thread);
    my.thread = NULL;
}

#endif /* _WIN32 */
