/* See start_window.c. */
#ifndef FREEVIDEO_START_WINDOW_H
#define FREEVIDEO_START_WINDOW_H
#include <wchar.h>

#define FV_MISSING 1        /* why: the program is not there */

/* Before anything else. 1: another start of this file has the window, this one may end. */
int fv_start_begin(int argc, wchar_t **argv);

/* The program ended with `code`. Waits while a failure is shown. */
void fv_start_end(int code, int why);
#endif
