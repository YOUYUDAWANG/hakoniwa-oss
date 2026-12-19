#include "CinemaCues.h"
#include <Libavformat/avformat.h>
#include <Libavutil/mem.h>
#include <stdlib.h>
#include <string.h>

// Bounded memory input. A hole is a probe miss, never another network request.
typedef struct {
    const uint8_t *head, *tail;
    int64_t headSize, tailSize, length, pos, budget;
} CueInput;

static int read_region(void *opaque, uint8_t *dst, int size) {
    CueInput *in = opaque;
    const uint8_t *src;
    int64_t n;
    if (in->pos < in->headSize) {
        src = in->head + in->pos;
        n = in->headSize - in->pos;
    } else if (in->pos >= in->length - in->tailSize) {
        src = in->tail + (in->pos - (in->length - in->tailSize));
        n = in->length - in->pos;
    } else return AVERROR_EOF;
    if (n > size) n = size;
    if (n > in->budget) n = in->budget;
    if (n <= 0) return AVERROR_EOF;
    memcpy(dst, src, n);
    in->pos += n;
    in->budget -= n;
    return (int)n;
}

static int64_t seek_region(void *opaque, int64_t pos, int whence) {
    CueInput *in = opaque;
    if (whence == AVSEEK_SIZE) return in->length;
    if (whence != SEEK_SET || pos < 0 || pos > in->length) return -1;
    return in->pos = pos;
}

int cinema_read_cues(const uint8_t *head, int64_t headSize, const uint8_t *tail,
                     int64_t tailSize, int64_t length, CinemaCue **out) {
    *out = NULL;
    if (!head || !tail || headSize <= 0 || tailSize <= 0 || headSize > length || tailSize > length) return 0;
    const AVInputFormat *format = av_find_input_format("matroska");
    if (!format) return 0;
    CueInput input = {head, tail, headSize, tailSize, length, 0, 32 * 1024 * 1024};
    uint8_t *buffer = av_malloc(32768);
    if (!buffer) return 0;
    AVIOContext *io = avio_alloc_context(buffer, 32768, 0, &input, read_region, NULL, seek_region);
    if (!io) { av_free(buffer); return 0; }
    int count = 0;
    AVFormatContext *ctx = avformat_alloc_context();
    if (!ctx) goto cleanup;
    ctx->pb = io;
    ctx->flags |= AVFMT_FLAG_CUSTOM_IO;
    if (avformat_open_input(&ctx, NULL, format, NULL) < 0) goto cleanup;
    for (unsigned i = 0; i < ctx->nb_streams; i++) {
        AVStream *s = ctx->streams[i];
        if (s->codecpar->codec_type != AVMEDIA_TYPE_VIDEO || s->time_base.num <= 0 || s->time_base.den <= 0) continue;
        // Matroska may defer loading its cue table until the first seek.
        av_seek_frame(ctx, i, s->time_base.den / s->time_base.num, AVSEEK_FLAG_BACKWARD);
        int n = avformat_index_get_entries_count(s);
        if (n < 2 || n > 250000) continue;
        *out = calloc(n, sizeof(CinemaCue));
        if (!*out) break;
        for (int j = 0; j < n; j++) {
            const AVIndexEntry *e = avformat_index_get_entry(s, j);
            if (!e || e->pos < 0 || e->pos >= length || e->timestamp < 0) continue;
            double t = e->timestamp * av_q2d(s->time_base);
            if (!count || t >= (*out)[count - 1].time)
                (*out)[count++] = (CinemaCue){t, e->pos};
        }
        break;
    }
cleanup:
    avformat_close_input(&ctx);
    av_freep(&io->buffer);
    avio_context_free(&io);
    return count;
}
