#pragma once
#include <stdint.h>
typedef struct { double time; int64_t offset; } CinemaCue;
// The caller owns *out and frees it with free().
int cinema_read_cues(const uint8_t *head, int64_t headSize, const uint8_t *tail,
                     int64_t tailSize, int64_t length, CinemaCue **out);
