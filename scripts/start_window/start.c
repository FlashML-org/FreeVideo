/* What FreeVideo's icon on the desktop starts. (Windows)
 *
 * It shows the small window (start_window.c) at once, then starts FreeVideo.exe as a double click does and waits for it.
 *
 *   <FreeVideo's folder>\application\<fingerprint>\FreeVideo.exe    one folder for each program, this one among them
 *   <FreeVideo's folder>\opened\program.txt                         the name of the folder of the program to start
 *
 * Both are written by freevideo_engine/start_program.py. Nothing is written, loaded or read from the net here.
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

static wchar_t own[ROOM], home[ROOM], program[ROOM];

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

static int take(const wchar_t *folder)
{
    wchar_t path[ROOM];
    if (!fingerprint(folder)) return 0;
    _snwprintf_s(path, ROOM, _TRUNCATE, L"%ls\\application\\%ls\\" PROGRAM, home, folder);
    if (!_wcsicmp(path, own) || !there(path)) return 0;
    wcscpy_s(program, ROOM, path);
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

/* What follows the name of this program on its command line, as it was given. */
static const wchar_t *arguments(void)
{
    const wchar_t *at = GetCommandLineW();
    int quoted = 0;
    for (; *at && (quoted || (*at != L' ' && *at != L'\t')); at++) if (*at == L'"') quoted = !quoted;
    while (*at == L' ' || *at == L'\t') at++;
    return at;
}

/* Starts the program and waits for its end; 0 when it did not start. */
static int start(DWORD *code)
{
    size_t room = wcslen(program) + wcslen(arguments()) + 8;
    wchar_t *line = malloc(room * sizeof(wchar_t));
    STARTUPINFOW how;
    PROCESS_INFORMATION made;
    BOOL began;
    if (!line) return 0;
    _snwprintf_s(line, room, _TRUNCATE, L"\"%ls\" %ls", program, arguments());
    GetStartupInfoW(&how);
    how.lpReserved = NULL; how.cbReserved2 = 0; how.lpReserved2 = NULL;
    how.dwFlags &= ~(DWORD)(STARTF_USESTDHANDLES | STARTF_TITLEISLINKNAME);
    how.lpTitle = NULL;
    SetEnvironmentVariableW(L"PYINSTALLER_RESET_ENVIRONMENT", L"1");      /* it is not to take itself for a part of a program that started this one */
    AllowSetForegroundWindow(ASFW_ANY);
    began = CreateProcessW(program, line, NULL, NULL, FALSE, 0, NULL, NULL, &how, &made);
    *code = began ? 0 : GetLastError();
    free(line);
    if (!began) return 0;
    CloseHandle(made.hThread);
    WaitForSingleObject(made.hProcess, INFINITE);
    if (!GetExitCodeProcess(made.hProcess, code)) *code = 1;
    CloseHandle(made.hProcess);
    return 1;
}

int WINAPI wWinMain(HINSTANCE me, HINSTANCE before, PWSTR line, int show)
{
    DWORD code = 1, n = GetModuleFileNameW(NULL, own, ROOM);
    wchar_t *end;
    int i;
    (void)me; (void)before; (void)line; (void)show;
    if (!n || n >= ROOM) return 1;
    if (__argc == 2 && !wcscmp(__wargv[1], L"/check")) return 0;       /* FreeVideo asks whether it may run here */
    if (fv_start_begin(__argc, __wargv)) return 0;      /* another start has the window */
    wcscpy_s(home, ROOM, own);
    for (i = 0; i < 3; i++) if ((end = wcsrchr(home, L'\\')) != NULL) *end = 0;      /* ...\application\<fingerprint>\FreeVideo.exe */
    if (!find_program()) {
        fv_start_end(1, FV_MISSING);
        return 1;
    }
    start(&code);
    fv_start_end((int)code, 0);
    return (int)code;
}
