/* See start_window.c. */
#ifndef FREEVIDEO_START_WINDOW_H
#define FREEVIDEO_START_WINDOW_H
#include <wchar.h>

#define FV_MISSING 1        /* why: the program is not there */
#define FV_ALONE 2          /* or this is not the one in an installation, a download for example */

/* Before anything else. 1: another start of this file has the window, this one may end. */
int fv_start_begin(int argc, wchar_t **argv);

/* Whether the small window still waits: the program's own was not there yet, and nothing was said of a failure. */
int fv_start_waits(void);

/* The program ended with `code`. Waits while a failure is shown. */
void fv_start_end(int code, int why);
#endif
