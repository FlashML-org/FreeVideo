/* What FreeVideo's icon on the desktop starts. (Windows)
 *
 * It shows the small window (start_window.c) at once, then starts FreeVideo.exe itself and waits for it. Where the files an earlier
 * start of that very FreeVideo.exe unpacked were kept and are all there, it tells the program to use them, which saves the seconds of
 * unpacking; in every other case, and when that start did not get as far as its window, FreeVideo.exe is started as a double click does.
 *
 *   <FreeVideo's folder>\application\<fingerprint>\FreeVideo.exe    one folder for each program, this one among them
 *   <FreeVideo's folder>\opened\program.txt                         the name of the folder of the program to start
 *   <FreeVideo's folder>\opened\<first 16 of it>\files.txt          what was kept: "bytes<tab>name" a line, the last one "all<tab>how many"
 *   <FreeVideo's folder>\opened\<first 16 of it>\_MEI00000000\      the files, and no other ones
 *
 * All of that is written by freevideo_engine/start_program.py. Nothing is written, loaded or read from the net here. The three variables
 * are the ones FreeVideo.exe's own first process hands to its second one (PyInstaller 6.22.3, bootloader/src/pyi_main.c); a program with
 * the rights of an administrator takes them only from that first process, so it is always started the usual way.
 */
#ifndef UNICODE
#define UNICODE
#endif
#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#include "start_window.h"

#define ROOM 2048
#define PROGRAM L"FreeVideo.exe"
#define KEPT L"_MEI00000000"

static wchar_t own[ROOM], home[ROOM], program[ROOM], kept[ROOM], name[128];

static int there(const wchar_t *path)
{
    DWORD is = GetFileAttributesW(path);
    return is != INVALID_FILE_ATTRIBUTES && !(is & FILE_ATTRIBUTE_DIRECTORY);
}

/* A whole small file, ended with 0; NULL when it is not there or larger than `most`. */
static char *read_all(const wchar_t *path, DWORD most)
{
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
    LARGE_INTEGER size;
    DWORD got = 0;
    char *text = NULL;
    if (file == INVALID_HANDLE_VALUE) return NULL;
    if (GetFileSizeEx(file, &size) && size.QuadPart <= most && (text = malloc((size_t)size.QuadPart + 1)) != NULL) {
        if (!ReadFile(file, text, (DWORD)size.QuadPart, &got, NULL) || got != (DWORD)size.QuadPart) { free(text); text = NULL; }
        else text[got] = 0;
    }
    CloseHandle(file);
    return text;
}

/* The folder of a program: 64 letters of its fingerprint, or those, a line and 8 more. */
static int fingerprint(const wchar_t *text)
{
    size_t i, n = wcslen(text);
    if (n != 64 && n != 73) return 0;
    for (i = 0; i < n; i++)
        if (i == 64 ? text[i] != L'-' : !((text[i] >= L'0' && text[i] <= L'9') || (text[i] >= L'a' && text[i] <= L'f'))) return 0;
    return 1;
}

/* Whether this one lies where FreeVideo puts it: ...\application\<fingerprint>\FreeVideo.exe. One that was downloaded by hand opens nothing. */
static int installed(void)
{
    wchar_t path[ROOM], *at;
    wcscpy_s(path, ROOM, own);
    if ((at = wcsrchr(path, L'\\')) == NULL || _wcsicmp(at, L"\\" PROGRAM)) return 0;
    *at = 0;
    if ((at = wcsrchr(path, L'\\')) == NULL || !fingerprint(at + 1)) return 0;
    *at = 0;
    return (at = wcsrchr(path, L'\\')) != NULL && !_wcsicmp(at, L"\\application");
}

static int take(const wchar_t *folder)
{
    wchar_t path[ROOM];
    if (!fingerprint(folder)) return 0;
    _snwprintf_s(path, ROOM, _TRUNCATE, L"%ls\\application\\%ls\\" PROGRAM, home, folder);
    if (!_wcsicmp(path, own) || !there(path)) return 0;
    wcscpy_s(program, ROOM, path);
    wcscpy_s(name, 128, folder);
    return 1;
}

/* The program program.txt names; when it has gone, the one that was put there last. */
static int find_program(void)
{
    wchar_t path[ROOM], folder[128] = L"", newest[128] = L"";
    WIN32_FIND_DATAW row;
    FILETIME last = {0, 0};
    HANDLE rows;
    char *text;
    _snwprintf_s(path, ROOM, _TRUNCATE, L"%ls\\opened\\program.txt", home);
    if ((text = read_all(path, 4096)) != NULL) {
        int i;
        for (i = 0; i < 127 && text[i] > ' ' && text[i] < 127; i++) { folder[i] = (wchar_t)text[i]; folder[i + 1] = 0; }
        free(text);
        if (take(folder)) return 1;
    }
    _snwprintf_s(path, ROOM, _TRUNCATE, L"%ls\\application\\*", home);
    rows = FindFirstFileW(path, &row);
    if (rows == INVALID_HANDLE_VALUE) return 0;
    do {
        if ((row.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) && CompareFileTime(&row.ftLastWriteTime, &last) > 0 && take(row.cFileName)) {
            last = row.ftLastWriteTime;
            wcscpy_s(newest, 128, row.cFileName);
        }
    } while (FindNextFileW(rows, &row));
    FindClose(rows);
    return newest[0] && take(newest);
}

/* Told apart as the program itself does it: a start for which the rights of an administrator were asked. */
static int administrator(void)
{
    HANDLE token;
    TOKEN_ELEVATION_TYPE is;
    DWORD size;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) return 1;
    if (!GetTokenInformation(token, TokenElevationType, &is, sizeof(is), &size)) is = TokenElevationTypeFull;
    CloseHandle(token);
    return is == TokenElevationTypeFull;
}

static void list_path(wchar_t *path)
{
    _snwprintf_s(path, ROOM, _TRUNCATE, L"%ls\\opened\\%.16ls\\files.txt", home, name);
}

/* How many files there are below `path`, which ends with a backslash; one too many when it holds a link or cannot be read. */
static unsigned long files_below(wchar_t *path, unsigned long most)
{
    WIN32_FIND_DATAW one;
    size_t base = wcslen(path);
    unsigned long many = 0;
    HANDLE list;
    if (base + 2 >= ROOM) return most + 1;
    wcscat_s(path, ROOM, L"*");
    list = FindFirstFileExW(path, FindExInfoBasic, &one, FindExSearchNameMatch, NULL, FIND_FIRST_EX_LARGE_FETCH);
    path[base] = 0;
    if (list == INVALID_HANDLE_VALUE) return most + 1;
    do {
        if (!wcscmp(one.cFileName, L".") || !wcscmp(one.cFileName, L"..")) continue;
        if ((one.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) || base + wcslen(one.cFileName) + 2 >= ROOM) { many = most + 1; break; }
        if (!(one.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) { many++; continue; }
        wcscat_s(path, ROOM, one.cFileName);
        wcscat_s(path, ROOM, L"\\");
        many += files_below(path, most);
        path[base] = 0;
    } while (many <= most && FindNextFileW(list, &one));
    FindClose(list);
    return many;
}

/* Whether every file that was kept is there with the size it had, and nothing else. */
static int find_kept(void)
{
    wchar_t path[ROOM], file[1024];
    char *text, *at, *end;
    unsigned long many = 0;
    int whole = 0;
    size_t base;
    if (administrator()) return 0;
    list_path(path);
    if ((text = read_all(path, 4u << 20)) == NULL) return 0;
    _snwprintf_s(kept, ROOM, _TRUNCATE, L"%ls\\opened\\%.16ls\\" KEPT, home, name);
    wcscpy_s(path, ROOM, kept);
    wcscat_s(path, ROOM, L"\\");
    base = wcslen(path);
    for (at = text; *at; at = end + 1) {
        WIN32_FILE_ATTRIBUTE_DATA is;
        char *tab = strchr(at, '\t');
        end = strchr(at, '\n');
        if (!end || !tab || tab > end) break;
        *end = 0;
        if (!strncmp(at, "all\t", 4)) { whole = strtoul(tab + 1, NULL, 10) == many && many > 0; break; }
        if (strstr(tab, "..") || !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, tab + 1, -1, file, 1024) || base + wcslen(file) >= ROOM) break;
        wcscpy_s(path + base, ROOM - base, file);
        if (base + wcslen(file) >= MAX_PATH) break;         /* FreeVideo.exe itself would not find it */
        if (!many) {            /* second names keep the rights of the folder they were unpacked to: another person may not read them */
            HANDLE one = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, 0, NULL);
            if (one == INVALID_HANDLE_VALUE) break;
            CloseHandle(one);
        }
        if (!GetFileAttributesExW(path, GetFileExInfoStandard, &is) || (is.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
            || (((unsigned long long)is.nFileSizeHigh << 32) | is.nFileSizeLow) != _strtoui64(at, NULL, 10)) break;
        many++;
    }
    free(text);
    path[base] = 0;
    return whole && files_below(path, many) == many;
}

/* What follows the name of this program on its command line, as it was given. */
static const wchar_t *arguments(void)
{
    const wchar_t *at = GetCommandLineW();
    int quoted = 0;
    for (; *at && (quoted || (*at != L' ' && *at != L'\t')); at++) if (*at == L'"') quoted = !quoted;
    while (*at == L' ' || *at == L'\t') at++;
    return at;
}

/* A message box of the program, from before it is to be seen: FreeVideo's own windows are of another kind. */
static BOOL CALLBACK is_box(HWND window, LPARAM found)
{
    wchar_t kind[32];
    if (!GetClassNameW(window, kind, 32) || wcscmp(kind, L"#32770")) return TRUE;
    *(int *)found = 1;
    return FALSE;
}

/* Waits for the end of a start with kept files. Where they are not good enough for the program to load at all, it says so in a box and
   stays: nobody is to see that, the next start unpacks its own files. */
static void wait_kept(const PROCESS_INFORMATION *made)
{
    while (WaitForSingleObject(made->hProcess, 10) == WAIT_TIMEOUT) {
        int found = 0;
        if (!fv_start_waits()) break;
        EnumThreadWindows(made->dwThreadId, is_box, (LPARAM)&found);
        if (found && TerminateProcess(made->hProcess, 1)) break;
    }
}

/* Starts the program and waits for its end; 0 when it did not start. */
static int start(int with_kept, DWORD *code)
{
    size_t room = wcslen(program) + wcslen(arguments()) + 8;
    wchar_t *line = malloc(room * sizeof(wchar_t));
    STARTUPINFOW mine, how;
    PROCESS_INFORMATION made;
    BOOL began;
    int again = with_kept && fv_start_waits();      /* should it fail, it is started once more from here */
    UINT errors = 0;
    if (!line) return 0;
    _snwprintf_s(line, room, _TRUNCATE, L"\"%ls\" %ls", program, arguments());
    /* Of how this start itself was begun only the way its window is to be shown is handed on. Once the small window has named itself for
       the taskbar, Windows says of this process that its title is that name: a program begun with that and no title has its memory spoiled
       as soon as it names itself too, as FreeVideo does. */
    GetStartupInfoW(&mine);
    ZeroMemory(&how, sizeof(how));
    how.cb = sizeof(how);
    how.dwFlags = mine.dwFlags & STARTF_USESHOWWINDOW;
    how.wShowWindow = mine.wShowWindow;
    SetEnvironmentVariableW(L"_PYI_ARCHIVE_FILE", with_kept ? program : NULL);
    SetEnvironmentVariableW(L"_PYI_APPLICATION_HOME_DIR", with_kept ? kept : NULL);
    SetEnvironmentVariableW(L"_PYI_PARENT_PROCESS_LEVEL", with_kept ? L"0" : NULL);
    SetEnvironmentVariableW(L"PYINSTALLER_RESET_ENVIRONMENT", with_kept ? NULL : L"1");
    SetEnvironmentVariableW(L"FREEVIDEO_START_WAITS", again ? L"1" : NULL);     /* start_program.open_anew */
    AllowSetForegroundWindow(ASFW_ANY);
    /* Of a library that is no library any more Windows itself says so in a box, which is none of the program's and keeps it waiting.
       Begun like this the program is told in place of the person, until its window is there (start_program.shown). */
    if (again) { errors = SetErrorMode(SEM_FAILCRITICALERRORS); SetErrorMode(errors | SEM_FAILCRITICALERRORS); }
    began = CreateProcessW(program, line, NULL, NULL, FALSE, 0, NULL, NULL, &how, &made);
    *code = began ? 0 : GetLastError();
    if (again) SetErrorMode(errors);
    free(line);
    if (!began) return 0;
    if (with_kept) wait_kept(&made);
    CloseHandle(made.hThread);
    WaitForSingleObject(made.hProcess, INFINITE);
    if (!GetExitCodeProcess(made.hProcess, code)) *code = 1;
    CloseHandle(made.hProcess);
    return 1;
}

int WINAPI wWinMain(HINSTANCE me, HINSTANCE before, PWSTR line, int show)
{
    DWORD code = 1, n = GetModuleFileNameW(NULL, own, ROOM);
    wchar_t *end, list[ROOM];
    int with_kept, i;
    (void)me; (void)before; (void)line; (void)show;
    if (!n || n >= ROOM) return 1;
    if (__argc == 2 && !wcscmp(__wargv[1], L"/check")) return 0;       /* FreeVideo asks whether it may run here */
    if (fv_start_begin(__argc, __wargv)) return 0;      /* another start has the window */
    wcscpy_s(home, ROOM, own);
    for (i = 0; i < 3; i++) if ((end = wcsrchr(home, L'\\')) != NULL) *end = 0;      /* ...\application\<fingerprint>\FreeVideo.exe */
    if (!installed() || !find_program()) {
        fv_start_end(1, installed() ? FV_MISSING : FV_ALONE);
        return 1;
    }
    with_kept = find_kept();
    start(with_kept, &code);
    if (with_kept && code && fv_start_waits()) {
        list_path(list);
        DeleteFileW(list);          /* those files are not enough after all: the program keeps others once it is open */
        start(0, &code);
    }
    fv_start_end((int)code, 0);
    return (int)code;
}
