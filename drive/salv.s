; salv.s: read one sector's data block raw, for Read → Salvage image (2026-12-02).
;
; Runs as an "execute" job ($E0) from buffer 2 ($0500), like erase.s: the controller steps
; the head to the track in the header table ($0A), selects the speed zone and spins the
; motor up, without reading any header (Erase works on blank tracks). Then this code:
;
; 1. Finds the wanted sector's header by comparing only what identifies it: the header
;    marker ($52, the first GCR byte of a header block) and the GCR bits of the sector and
;    track numbers, which the Mac precomputes into WANT2–WANT4. The header checksum and the
;    disk ID are never looked at: the ROM's SEAK ($F3B1) rejects a header whose checksum is
;    bad ($09, 27 READ ERROR) and its SRCH ($F510) compares the whole GCR header including
;    checksum and ID ($02 when it doesn't match), so a damaged header hides an intact data
;    block from every DOS read (c64-inside-commodore-dos p.405–409; ROM 325302-01 +
;    901229-05 read off Antti's 1541 and disassembled, identical to VICE's).
; 2. At the next sync, reads the data block as the ROM's read job does ($F4D1): 256 GCR
;    bytes, then 70 more (326 in all), but doesn't decode them: they go to buffer 3 ($0600)
;    and to $01BA–$01FF (where the ROM keeps its overflow too), and the Mac decodes them, so
;    a damaged block can be examined bit by bit. The 5 header bytes read go to $01B0–$01B4.
;
; Result in A through the ROM's job exit $F969: $01 data block read, $02 no matching header
; in 255 syncs (about six turns), $03 no sync in about 0.7 s (three turns and more).
;
; Its own sync wait, not the ROM's SYNC ($F556): that one gives up after 20 ms, so a job that
; started inside a longer sync-free stretch failed with $03 although the wanted sector came
; round later (2026-12-02, TROUBLE disk track 34, where an image write had been stopped: every
; sector after the stretch failed at once, d64copy read them).
;
; Timing: the header holds 10 GCR bytes and a gap of 8 follows, so after the 5 read there
; are about 13 byte times (well over 300 cycles) for the compare before the data sync.
; The data loops take 18–20 cycles a byte; a byte arrives every 26 µs or more.
;
; Build: cl65 -t none --start-addr 0x500 -o salv.bin salv.s
; The bytes are embedded in diskmasher.py (SALV_CODE); rebuild and update both together.

        .setcpu "6502"

DATA    = $1C01         ; VIA 2 port A: GCR byte from the head
DRVB    = $1C00         ; VIA 2 port B: bit 7 = 0 while a sync mark passes
JOBEXIT = $F969         ; store A as the job result, back to the job loop
RAW     = $0600         ; 256 raw GCR bytes of the data block
OVER    = $01BA         ; the other 70
HDR     = $01B0         ; the 5 header GCR bytes of the match
WANT2   = $05F0         ; low nibble of header GCR byte 2 (sector, high bits)
WANT3   = $05F1         ; header GCR byte 3 (sector, low bits; track, high bits)
WANT4   = $05F2         ; header GCR byte 4 (track, low bits)
CNT     = $05F3         ; syncs left to look at

        lda #$FF
        sta CNT
search: jsr sync
hdr:    bvc hdr         ; byte ready (SO pin sets V)
        clv
        lda DATA
        sta HDR,y       ; sync returns with Y = 0
        iny
        cpy #5
        bne hdr
        lda HDR
        cmp #$52        ; a header block?
        bne next
        lda HDR+2
        and #$0F
        cmp WANT2
        bne next
        lda HDR+3
        cmp WANT3
        bne next
        lda HDR+4
        cmp WANT4
        beq found
next:   dec CNT
        bne search
        lda #$02        ; no such header
        jmp JOBEXIT

found:  jsr sync        ; the data block's sync
d1:     bvc d1
        clv
        lda DATA
        sta RAW,y
        iny
        bne d1
        ldy #$BA
d2:     bvc d2
        clv
        lda DATA
        sta $0100,y     ; OVER: $01BA–$01FF
        iny
        bne d2
        lda #$01
        jmp JOBEXIT

; Wait for a sync mark: 65536 rounds of 11 cycles, about 0.7 s. Like the ROM's SYNC: read
; the data port to reset the latch, clear V, return with Y = 0.
sync:   ldx #$00
        ldy #$00
s1:     bit DRVB
        bpl insync
        dex
        bne s1
        dey
        bne s1
        lda #$03        ; no sync at all
        jmp JOBEXIT
insync: lda DATA
        clv
        ldy #$00
        rts
