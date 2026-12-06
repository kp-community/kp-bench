/*
 * kpshot.c: a pass-through renderer that saves chosen frames of whatever renderer it wraps.
 *
 * The game loads this DLL as its renderer (installed under the name ref_gl.dll). It loads the real renderer named
 * by the KPSHOT_REAL environment variable, passes the renderer interface through unchanged and wraps three exports:
 *
 *   BeginRegistration  resets the world-frame counter (a new map or demo starts)
 *   RenderFrame        counts the frames that draw the world (render flags without NOWORLDMODEL)
 *   EndFrame           on a wanted frame, reads the finished back buffer and writes
 *                      KPSHOT_DIR\kpshot_<frame>.tga (uncompressed 24-bit) before the real EndFrame swaps buffers
 *
 * KPSHOT_FRAMES is a comma-separated list of world-frame numbers, counted from 1 after each BeginRegistration.
 * The same code reads back every renderer, so images from different renderers are captured the same way.
 *
 * Build (32-bit): see build.cmd
 */
#include <windows.h>
#include <GL/gl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "kpref.h"
#include "kppace.h"

#define MAX_WANTED	512

static kpref_exports_t	real;
static int				wanted[MAX_WANTED], num_wanted;
static int				frame, pending;
static char				outdir[MAX_PATH];

static void LoadSettings (void)
{
	char	buf[8192], *p;

	num_wanted = 0;
	if (GetEnvironmentVariableA ("KPSHOT_FRAMES", buf, sizeof(buf)))
		for (p = strtok (buf, ", "); p && num_wanted < MAX_WANTED; p = strtok (NULL, ", "))
			wanted[num_wanted++] = atoi (p);
	if (!GetEnvironmentVariableA ("KPSHOT_DIR", outdir, sizeof(outdir)))
		strcpy (outdir, ".");
}

static void WriteShot (int number)
{
	GLint			vp[4];
	int				w, h, i, size;
	unsigned char	*pix, hdr[18], t;
	char			path[MAX_PATH + 32];
	FILE			*f;

	glGetIntegerv (GL_VIEWPORT, vp);
	w = vp[2];
	h = vp[3];
	if (w <= 0 || h <= 0)
		return;
	size = w * h * 3;
	pix = (unsigned char *)malloc (size);
	if (!pix)
		return;
	glPixelStorei (GL_PACK_ALIGNMENT, 1);
	glReadBuffer (GL_BACK);
	glReadPixels (0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE, pix);
	for (i = 0; i < size; i += 3)		// RGB to BGR
	{
		t = pix[i];
		pix[i] = pix[i + 2];
		pix[i + 2] = t;
	}
	memset (hdr, 0, sizeof(hdr));
	hdr[2] = 2;							// uncompressed true colour, bottom-up (as read back)
	hdr[12] = w & 255;	hdr[13] = w >> 8;
	hdr[14] = h & 255;	hdr[15] = h >> 8;
	hdr[16] = 24;
	sprintf (path, "%s\\kpshot_%d.tga", outdir, number);
	f = fopen (path, "wb");
	if (f)
	{
		fwrite (hdr, 1, sizeof(hdr), f);
		fwrite (pix, 1, size, f);
		fclose (f);
	}
	free (pix);
}

static void Wrap_BeginRegistration (char *map)
{
	frame = 0;
	pending = 0;
	((kpref_beginregistration_t)real.slot[KPREF_X_BEGINREGISTRATION]) (map);
}

static void Wrap_RenderFrame (void *fd)
{
	int		i, rdflags;

	((kpref_renderframe_t)real.slot[KPREF_X_RENDERFRAME]) (fd);
	rdflags = *(int *)((char *)fd + KPREF_REFDEF_RDFLAGS_OFFSET);
	if (rdflags & KPREF_RDF_NOWORLDMODEL)
		return;
	frame++;
	for (i = 0; i < num_wanted; i++)
		if (wanted[i] == frame)
			pending = frame;
}

static void Wrap_EndFrame (void)
{
	if (pending)
	{
		WriteShot (pending);
		pending = 0;
	}
	Pace ();
	((kpref_endframe_t)real.slot[KPREF_X_ENDFRAME]) ();
}

__declspec(dllexport) kpref_exports_t GetRefAPI (kpref_imports_t imports)
{
	char				path[MAX_PATH];
	HMODULE				dll;
	kpref_getrefapi_t	get;
	kpref_exports_t		out;

	memset (&out, 0, sizeof(out));		// version 0: the game refuses it
	if (!GetEnvironmentVariableA ("KPSHOT_REAL", path, sizeof(path)))
		return out;
	dll = LoadLibraryA (path);
	if (!dll)
		return out;
	get = (kpref_getrefapi_t)GetProcAddress (dll, "GetRefAPI");
	if (!get)
		return out;
	LoadSettings ();
	real = get (imports);
	out = real;
	out.slot[KPREF_X_BEGINREGISTRATION] = (void *)Wrap_BeginRegistration;
	out.slot[KPREF_X_RENDERFRAME] = (void *)Wrap_RenderFrame;
	out.slot[KPREF_X_ENDFRAME] = (void *)Wrap_EndFrame;
	return out;
}
