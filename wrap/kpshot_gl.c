/*
 * kpshot_gl.c: an OpenGL proxy that saves chosen frames of whatever the game renders. Built as kpshot_opengl32.dll.
 *
 * Select it with the game's gl_driver setting (+set gl_driver kpshot_opengl32). Every OpenGL entry point is an exported
 * jump stub (names from kpshot_gl_names.inc, made by genexports.py) into the module found by LoadLibrary("opengl32.dll").
 * That uses the normal DLL search, so an opengl32.dll wrapper placed next to the game executable is used exactly as it is
 * without the proxy.
 *
 * The DLL name contains "opengl32" on purpose: the game treats a driver whose name lacks it as a "mini driver" and sets
 * the pixel format through that driver's wglSetPixelFormat, which modern opengl32.dll does not honour.
 *
 * Frames are counted at the buffer swap, and the back buffer is read just before it. A renderer swaps with either
 * wglSwapBuffers (resolved through the proxy, hooked here) or gdi32's SwapBuffers. For the second case the proxy
 * redirects the SwapBuffers import-table entries of the modules loaded in the process, in memory only (no file is
 * changed). Both paths end in the same function.
 *
 * Settings (environment):
 *   KPSHOT_FRAMES  comma-separated frame numbers to save, counted from 1
 *   KPSHOT_DIR     output folder
 *   KPSHOT_COUNT   "depth" (default): count only swaps of frames that enabled the depth test (the 3D view)
 *                  "world": count only swaps of frames that set up a 3D projection with glFrustum
 *                  "swap": count every swap
 * A short log (kpshot_gl.log) in the output folder records the OpenGL module chained to, the hooks and each saved frame.
 *
 * Build (32-bit): see build.cmd
 */
#include <windows.h>
#include <tlhelp32.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <string.h>
#include "kppace.h"

#ifndef _M_IX86
#error kpshot_gl must be built for 32-bit x86: the game is a 32-bit program
#endif

#define MAX_WANTED	1024
#define GL_BACK				0x0405
#define GL_RGB				0x1907
#define GL_UNSIGNED_BYTE	0x1401
#define GL_PACK_ALIGNMENT	0x0D05
#define GL_READ_BUFFER		0x0C02
#define GL_VIEWPORT			0x0BA2

static void __cdecl Init (void);

/* every OpenGL entry point is an exported stub that jumps through gl_table[i]; the table is filled on the first call */
#define GLFN(i, name)	+1
enum { NUM_GL = 0
#include "kpshot_gl_names.inc"
};
#undef GLFN
static void			*gl_table[NUM_GL];
static const char	*gl_names[NUM_GL] = {
#define GLFN(i, name)	#name,
#include "kpshot_gl_names.inc"
#undef GLFN
};
#define GLFN(i, name)	__pragma(comment(linker, "/EXPORT:" #name "=_stub_" #name)) __declspec(naked) void stub_##name (void) { \
	__asm mov eax, offset gl_table __asm mov eax, [eax + i * 4] \
	__asm test eax, eax __asm jnz go \
	__asm call Init __asm mov eax, offset gl_table __asm mov eax, [eax + i * 4] \
	__asm go: __asm jmp eax }
#include "kpshot_gl_names.inc"
#undef GLFN

static void WINAPI kp_glFrustum (double l, double r, double b, double t, double n, double f);
static void WINAPI kp_glEnable (unsigned cap);
static BOOL WINAPI kp_wglSwapBuffers (HDC dc);
static BOOL WINAPI kp_SwapBuffers (HDC dc);

typedef void (WINAPI *fn_frustum)(double, double, double, double, double, double);
typedef BOOL (WINAPI *fn_swap)(HDC);
typedef void (WINAPI *fn_readpixels)(int, int, int, int, unsigned, unsigned, void *);
typedef void (WINAPI *fn_pixelstorei)(unsigned, int);
typedef void (WINAPI *fn_readbuffer)(unsigned);
typedef void (WINAPI *fn_getintegerv)(unsigned, int *);

static HMODULE		chain;
static void (WINAPI *c_enable)(unsigned);
static fn_frustum	c_frustum;
static fn_swap		c_wglswap, c_swap;
static int			wanted[MAX_WANTED], num_wanted, count_swaps, count_depth;
static int			frame, world_seen, ready, swaps, hooked_entries;
static volatile int	in_wglswap;
static char			outdir[MAX_PATH];

static void Logf (const char *fmt, ...)
{
	char	path[MAX_PATH + 32];
	FILE	*f;
	va_list	ap;

	sprintf (path, "%s\\kpshot_gl.log", outdir);
	f = fopen (path, "a");
	if (!f)
		return;
	va_start (ap, fmt);
	vfprintf (f, fmt, ap);
	va_end (ap);
	fclose (f);
}

/* redirects the import-table entries of every loaded module that point at the real gdi32 SwapBuffers */
static void HookImports (HMODULE self)
{
	HMODULE			gdi = GetModuleHandleA ("gdi32.dll");
	void			*real = gdi ? (void *)GetProcAddress (gdi, "SwapBuffers") : NULL;
	HANDLE			snap;
	MODULEENTRY32	me;

	if (!real)
		return;
	c_swap = (fn_swap)real;
	snap = CreateToolhelp32Snapshot (TH32CS_SNAPMODULE, 0);
	if (snap == INVALID_HANDLE_VALUE)
		return;
	me.dwSize = sizeof(me);
	if (Module32First (snap, &me))
		do
		{
			unsigned char			*base = (unsigned char *)me.modBaseAddr;
			IMAGE_DOS_HEADER		*dos = (IMAGE_DOS_HEADER *)base;
			IMAGE_NT_HEADERS		*nt;
			IMAGE_DATA_DIRECTORY	*dir;
			IMAGE_IMPORT_DESCRIPTOR	*imp;

			if ((HMODULE)base == self || dos->e_magic != IMAGE_DOS_SIGNATURE)
				continue;
			nt = (IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
			if (nt->Signature != IMAGE_NT_SIGNATURE)
				continue;
			dir = &nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
			if (!dir->VirtualAddress)
				continue;
			for (imp = (IMAGE_IMPORT_DESCRIPTOR *)(base + dir->VirtualAddress); imp->Name; imp++)
			{
				void	**slot = (void **)(base + imp->FirstThunk);

				for (; *slot; slot++)
					if (*slot == real)
					{
						DWORD	old;

						if (VirtualProtect (slot, sizeof(void *), PAGE_READWRITE, &old))
						{
							*slot = (void *)kp_SwapBuffers;
							VirtualProtect (slot, sizeof(void *), old, &old);
							hooked_entries++;
							Logf ("hooked the SwapBuffers import of %s\n", me.szModule);
						}
					}
			}
		} while (Module32Next (snap, &me));
	CloseHandle (snap);
}

static void __cdecl Init (void)
{
	char	buf[16384], mode[32], path[MAX_PATH], *p;
	int		k;
	HMODULE	self = NULL;

	if (ready)
		return;
	ready = 1;
	mode[0] = 0;
	if (GetEnvironmentVariableA ("KPSHOT_FRAMES", buf, sizeof(buf)))
		for (p = strtok (buf, ", "); p && num_wanted < MAX_WANTED; p = strtok (NULL, ", "))
			wanted[num_wanted++] = atoi (p);
	if (!GetEnvironmentVariableA ("KPSHOT_DIR", outdir, sizeof(outdir)))
		strcpy (outdir, ".");
	GetEnvironmentVariableA ("KPSHOT_COUNT", mode, sizeof(mode));
	count_swaps = !strcmp (mode, "swap");
	count_depth = strcmp (mode, "world") != 0 && !count_swaps;
	chain = LoadLibraryA ("opengl32.dll");
	if (!chain)
	{
		Logf ("chain (none)\n");
		return;
	}
	for (k = 0; k < NUM_GL; k++)
	{
		gl_table[k] = (void *)GetProcAddress (chain, gl_names[k]);
		if (!strcmp (gl_names[k], "glFrustum"))
		{
			c_frustum = (fn_frustum)gl_table[k];
			gl_table[k] = (void *)kp_glFrustum;
		}
		else if (!strcmp (gl_names[k], "glEnable"))
		{
			c_enable = (void (WINAPI *)(unsigned))gl_table[k];
			gl_table[k] = (void *)kp_glEnable;
		}
		else if (!strcmp (gl_names[k], "wglSwapBuffers"))
		{
			c_wglswap = (fn_swap)gl_table[k];
			gl_table[k] = (void *)kp_wglSwapBuffers;
		}
	}
	GetModuleHandleExA (GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCSTR)Init, &self);
	GetModuleFileNameA (chain, path, sizeof(path));
	Logf ("chain %s\n", path);
	HookImports (self);
	Logf ("%d SwapBuffers import entries hooked\n", hooked_entries);
}

static void WriteShot (HDC dc, int number)
{
	RECT			rc;
	HWND			wnd;
	int				w, h, i, size, oldalign, oldread, vp[4];
	unsigned char	*pix, hdr[18], t;
	char			path[MAX_PATH + 32];
	FILE			*f;
	fn_readpixels	readpixels = (fn_readpixels)GetProcAddress (chain, "glReadPixels");
	fn_pixelstorei	pixelstorei = (fn_pixelstorei)GetProcAddress (chain, "glPixelStorei");
	fn_readbuffer	readbuffer = (fn_readbuffer)GetProcAddress (chain, "glReadBuffer");
	fn_getintegerv	getintegerv = (fn_getintegerv)GetProcAddress (chain, "glGetIntegerv");

	if (!readpixels || !pixelstorei || !readbuffer || !getintegerv)
		return;
	wnd = WindowFromDC (dc);
	if (wnd && GetClientRect (wnd, &rc))
	{
		w = rc.right - rc.left;
		h = rc.bottom - rc.top;
	}
	else
	{
		getintegerv (GL_VIEWPORT, vp);
		w = vp[2];
		h = vp[3];
	}
	if (w <= 0 || h <= 0)
		return;
	size = w * h * 3;
	pix = (unsigned char *)malloc (size);
	if (!pix)
		return;
	getintegerv (GL_PACK_ALIGNMENT, &oldalign);
	getintegerv (GL_READ_BUFFER, &oldread);
	pixelstorei (GL_PACK_ALIGNMENT, 1);
	readbuffer (GL_BACK);
	readpixels (0, 0, w, h, GL_RGB, GL_UNSIGNED_BYTE, pix);
	readbuffer ((unsigned)oldread);
	pixelstorei (GL_PACK_ALIGNMENT, oldalign);
	for (i = 0; i < size; i += 3)		// RGB to BGR
	{
		t = pix[i];
		pix[i] = pix[i + 2];
		pix[i + 2] = t;
	}
	memset (hdr, 0, sizeof(hdr));
	hdr[2] = 2;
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

static void WINAPI kp_glFrustum (double l, double r, double b, double t, double n, double f)
{
	world_seen = 1;
	if (c_frustum)
		c_frustum (l, r, b, t, n, f);
}

static void WINAPI kp_glEnable (unsigned cap)
{
	if (cap == 0x0B71 && count_depth)		// GL_DEPTH_TEST
		world_seen = 1;
	if (c_enable)
		c_enable (cap);
}

static void OnSwap (HDC dc)
{
	int		i;

	Init ();
	swaps++;
	if (count_swaps || world_seen)
	{
		frame++;
		for (i = 0; i < num_wanted; i++)
			if (wanted[i] == frame)
			{
				WriteShot (dc, frame);
				Logf ("saved frame %d (swap %d)\n", frame, swaps);
				break;
			}
	}
	world_seen = 0;
	Pace ();
}

static BOOL WINAPI kp_wglSwapBuffers (HDC dc)
{
	BOOL	r;

	OnSwap (dc);
	in_wglswap = 1;				// opengl32's own wglSwapBuffers may call the SwapBuffers import hooked below
	r = c_wglswap ? c_wglswap (dc) : FALSE;
	in_wglswap = 0;
	return r;
}

static BOOL WINAPI kp_SwapBuffers (HDC dc)
{
	if (!in_wglswap)
		OnSwap (dc);
	return c_swap ? c_swap (dc) : FALSE;
}

BOOL WINAPI DllMain (HINSTANCE inst, DWORD reason, LPVOID reserved)
{
	return TRUE;
}
