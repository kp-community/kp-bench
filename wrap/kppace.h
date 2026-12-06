/*
 * kppace.h: holds the game at a fixed frame rate (KPSHOT_FPS in the environment; unset or 0 = no limit).
 *
 * Some effects follow the real clock, not the demo's. Pictures of two setups can only be compared frame by frame if both
 * run at the same speed, so the capture DLLs call Pace before every buffer swap.
 */
#ifndef KPPACE_H
#define KPPACE_H

#include <windows.h>
#include <mmsystem.h>
#include <stdlib.h>

static void Pace (void)
{
	static int				rate = -1;
	static LARGE_INTEGER	freq, next;
	LARGE_INTEGER			now;
	char					buf[32];

	if (rate < 0)
	{
		rate = GetEnvironmentVariableA ("KPSHOT_FPS", buf, sizeof(buf)) ? atoi (buf) : 0;
		if (rate <= 0)
			rate = 0;
		else
			timeBeginPeriod (1);
		QueryPerformanceFrequency (&freq);
		QueryPerformanceCounter (&next);
	}
	if (!rate)
		return;
	next.QuadPart += freq.QuadPart / rate;
	QueryPerformanceCounter (&now);
	if (now.QuadPart > next.QuadPart)		// too slow: do not try to catch up
		next = now;
	while (now.QuadPart < next.QuadPart)
	{
		Sleep ((next.QuadPart - now.QuadPart) * 1000 / freq.QuadPart > 2 ? 1 : 0);
		QueryPerformanceCounter (&now);
	}
}

#endif
