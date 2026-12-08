#include "equalizer.h"

#include <math.h>
#include <string.h>

enum FilterType { HIGH_PASS, LOW_SHELF, PEAK, HIGH_SHELF };

static void make_filter(double c[EQ_COEFFICIENTS], enum FilterType type,
                        unsigned rate, double hz, double db, double q)
{
    const double tau = 6.283185307179586;
    const double omega = tau * fmin(hz, 0.45 * rate) / rate;
    const double x = cos(omega);
    const double sine = sin(omega);
    double b0, b1, b2, a0, a1, a2;
    if (type == HIGH_PASS) {
        const double alpha = sine / sqrt(2.0);
        b0 = b2 = (1 + x) / 2;
        b1 = -(1 + x);
        a0 = 1 + alpha;
        a1 = -2 * x;
        a2 = 1 - alpha;
    } else {
        const double a = pow(10.0, db / 40);
        if (type == PEAK) {
            const double alpha = sine / (2 * q);
            b0 = 1 + alpha * a;
            b1 = a1 = -2 * x;
            b2 = 1 - alpha * a;
            a0 = 1 + alpha / a;
            a2 = 1 - alpha / a;
        } else {
            /* Audio EQ Cookbook shelf, with shelf slope S = 1. */
            const double root = sqrt(2 * a) * sine;
            const double sum = a + 1;
            const double difference = a - 1;
            const double sign = type == HIGH_SHELF ? 1 : -1;
            b0 = a * (sum + sign * difference * x + root);
            b1 = -sign * 2 * a * (difference + sign * sum * x);
            b2 = a * (sum + sign * difference * x - root);
            a0 = sum - sign * difference * x + root;
            a1 = sign * 2 * (difference - sign * sum * x);
            a2 = sum - sign * difference * x - root;
        }
    }
    c[0] = b0 / a0;
    c[1] = b1 / a0;
    c[2] = b2 / a0;
    c[3] = a1 / a0;
    c[4] = a2 / a0;
}

void eq_init(InputEq *eq)
{
    atomic_init(&eq->revision, 0);
    for (unsigned i = 0; i < EQ_CONTROL_COUNT; ++i)
        atomic_init(&eq->controls[i], 0);
    eq_reset(eq);
}

void eq_reset(InputEq *eq)
{
    eq->rate = 0;
    eq->applied = 0;
    memset(eq->side, 0, sizeof(eq->side));
    for (unsigned i = 0; i < EQ_CONTROL_COUNT; ++i)
        atomic_store_explicit(&eq->controls[i], 0, memory_order_relaxed);
    atomic_store_explicit(&eq->revision, 0, memory_order_relaxed);
}

void eq_set(InputEq *eq, const int values[EQ_CONTROL_COUNT])
{
    bool changed = false;
    for (unsigned i = 0; i < EQ_CONTROL_COUNT; ++i)
        changed |= values[i] != atomic_load_explicit(&eq->controls[i], memory_order_relaxed);
    if (!changed)
        return;

    /* Only the control thread writes. The audio thread skips incomplete snapshots. */
    atomic_fetch_add(&eq->revision, 1);
    for (unsigned i = 0; i < EQ_CONTROL_COUNT; ++i)
        atomic_store(&eq->controls[i], values[i]);
    atomic_fetch_add(&eq->revision, 1);
}

static void set_filter(EqFilter *filter, const double target[EQ_COEFFICIENTS],
                       bool active, unsigned ramp)
{
    if (!ramp) {
        memcpy(filter->coefficient, target, sizeof(filter->coefficient));
        filter->z1 = filter->z2 = 0;
        filter->active = active;
        filter->ramp = 0;
    } else if (memcmp(filter->target, target, sizeof(filter->target))) {
        if (!filter->active) {
            memset(filter->coefficient, 0, sizeof(filter->coefficient));
            filter->coefficient[0] = 1;
            filter->z1 = filter->z2 = 0;
        }
        for (unsigned i = 0; i < EQ_COEFFICIENTS; ++i)
            filter->step[i] = (target[i] - filter->coefficient[i]) / ramp;
        filter->active = true;
        filter->ramp = ramp;
    }
    memcpy(filter->target, target, sizeof(filter->target));
    filter->target_active = active;
}

void eq_prepare(InputEq *eq, unsigned rate)
{
    unsigned revision = atomic_load(&eq->revision);
    if (!rate || (revision & 1u) || (rate == eq->rate && revision == eq->applied))
        return;
    int config[EQ_CONTROL_COUNT];
    for (unsigned i = 0; i < EQ_CONTROL_COUNT; ++i)
        config[i] = atomic_load(&eq->controls[i]);
    if (revision != atomic_load(&eq->revision))
        return;

    unsigned ramp = eq->rate == rate ? rate / 100 : 0;
    eq->applied = revision;
    eq->rate = rate;
    const bool enabled = config[EQ_ENABLED];
    const bool active[EQ_FILTER_COUNT] = {
        config[EQ_HPF], enabled && config[EQ_LOW_DB], enabled && config[EQ_LOW_MID_DB],
        enabled && config[EQ_HIGH_MID_DB], enabled && config[EQ_HIGH_DB],
    };
    const int hz[EQ_FILTER_COUNT] = {config[EQ_HPF_HZ], config[EQ_LOW_HZ],
        config[EQ_LOW_MID_HZ], config[EQ_HIGH_MID_HZ], config[EQ_HIGH_HZ]};
    const int db[EQ_FILTER_COUNT] = {0, config[EQ_LOW_DB], config[EQ_LOW_MID_DB],
        config[EQ_HIGH_MID_DB], config[EQ_HIGH_DB]};
    const double q[EQ_FILTER_COUNT] = {0, 0, config[EQ_LOW_MID_Q] / 10.0,
        config[EQ_HIGH_MID_Q] / 10.0, 0};
    const enum FilterType types[] = {HIGH_PASS, LOW_SHELF, PEAK, PEAK, HIGH_SHELF};

    for (unsigned i = 0; i < EQ_FILTER_COUNT; ++i) {
        double target[EQ_COEFFICIENTS] = {1, 0, 0, 0, 0};
        if (active[i])
            make_filter(target, types[i], rate, hz[i], db[i] / 10.0, q[i]);
        for (unsigned side = 0; side < 2; ++side)
            set_filter(&eq->side[side][i], target, active[i], ramp);
    }
}
