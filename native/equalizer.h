#ifndef KLANGPULT_EQUALIZER_H
#define KLANGPULT_EQUALIZER_H

#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

enum EqControl {
    EQ_ENABLED, EQ_HPF, EQ_HPF_HZ,
    EQ_LOW_HZ, EQ_LOW_DB,
    EQ_LOW_MID_HZ, EQ_LOW_MID_DB, EQ_LOW_MID_Q,
    EQ_HIGH_MID_HZ, EQ_HIGH_MID_DB, EQ_HIGH_MID_Q,
    EQ_HIGH_HZ, EQ_HIGH_DB,
    EQ_CONTROL_COUNT
};

enum { EQ_FILTER_COUNT = 5, EQ_COEFFICIENTS = 5 };

typedef struct {
    double coefficient[EQ_COEFFICIENTS], target[EQ_COEFFICIENTS], step[EQ_COEFFICIENTS];
    double z1, z2;
    unsigned ramp;
    bool active, target_active;
} EqFilter;

typedef struct {
    atomic_uint revision;
    atomic_int controls[EQ_CONTROL_COUNT];
    unsigned applied, rate;
    EqFilter side[2][EQ_FILTER_COUNT];
} InputEq;

void eq_init(InputEq *eq);
void eq_reset(InputEq *eq);
void eq_set(InputEq *eq, const int values[EQ_CONTROL_COUNT]);
void eq_prepare(InputEq *eq, unsigned rate);

static inline float eq_sample(EqFilter filters[EQ_FILTER_COUNT], float sample)
{
    double signal = isfinite(sample) ? sample : 0;
    for (unsigned band = 0; band < EQ_FILTER_COUNT; ++band) {
        EqFilter *filter = &filters[band];
        if (!filter->active)
            continue;
        double *c = filter->coefficient;
        if (filter->ramp) {
            for (unsigned i = 0; i < EQ_COEFFICIENTS; ++i)
                c[i] += filter->step[i];
            if (!--filter->ramp) {
                for (unsigned i = 0; i < EQ_COEFFICIENTS; ++i)
                    c[i] = filter->target[i];
                filter->active = filter->target_active;
                if (!filter->active) {
                    filter->z1 = filter->z2 = 0;
                    continue;
                }
            }
        }
        double filtered = c[0] * signal + filter->z1;
        filter->z1 = c[1] * signal - c[3] * filtered + filter->z2;
        filter->z2 = c[2] * signal - c[4] * filtered;
        signal = filtered;
    }
    return (float)signal;
}

#endif
