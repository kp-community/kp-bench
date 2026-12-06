/*
 * kpref.h: the part of the Kingpin renderer interface that kpshot needs.
 *
 * Kingpin: Life of Crime (v1.21) loads its renderer, ref_gl.dll, and calls its single export
 *
 *     refexport GetRefAPI (refimport imp);        // both tables are passed and returned by value
 *
 * The import table (what the engine gives the renderer) is 17 pointer-sized slots. The export table (what the
 * renderer gives the engine) is 33 dwords: slot 0 is the API version (3), slots 1..32 are function pointers.
 * kpshot treats both tables as opaque arrays and names only the export slots it replaces.
 *
 * This file is written for kp-bench and is MIT licensed like the rest of the repository.
 */
#ifndef KPREF_H
#define KPREF_H

#if !defined(_M_IX86) && !defined(__i386__)
#error kpshot must be built for 32-bit x86: the game is a 32-bit program
#endif

#define KPREF_API_VERSION		3		// export slot 0 of a renderer the retail engine accepts
#define KPREF_NUM_IMPORTS		17
#define KPREF_NUM_EXPORTS		33		// including the version dword

typedef struct { void *slot[KPREF_NUM_IMPORTS]; } kpref_imports_t;
typedef struct { void *slot[KPREF_NUM_EXPORTS]; } kpref_exports_t;	// slot[0] holds the version as an integer

// export slot numbers (index into kpref_exports_t.slot)
#define KPREF_X_BEGINREGISTRATION	3		// void (*)(char *map)
#define KPREF_X_RENDERFRAME			11		// void (*)(refdef_t *fd)
#define KPREF_X_ENDFRAME			29		// void (*)(void)

// refdef_t: only the render flags are read, at this byte offset
// (x, y, width, height: 16 bytes; fov_x, fov_y: 8; vieworg, viewangles: 24; blend: 16; time: 4)
#define KPREF_REFDEF_RDFLAGS_OFFSET	0x44
#define KPREF_RDF_NOWORLDMODEL		2		// set on frames that draw no world (menus, player setup screens)

typedef void (*kpref_beginregistration_t) (char *map);
typedef void (*kpref_renderframe_t) (void *refdef);
typedef void (*kpref_endframe_t) (void);

typedef kpref_exports_t (*kpref_getrefapi_t) (kpref_imports_t imports);

#endif
