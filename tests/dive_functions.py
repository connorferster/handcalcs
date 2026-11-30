"""Reusable calculation functions for the ``# hc: --dive`` tests (test_dive_render.py)."""


def plastic_moment(Z, F_y):
    M_p = Z * F_y
    return M_p


def flexural_capacity(Z, F_y, phi=0.9):
    """Factored flexural resistance."""
    # CSA S16 13.5
    M_p = plastic_moment(Z, F_y)  # hc: --dive
    M_r = phi * M_p
    return M_r


def area(b, h):
    A = b * h
    return A


def total(*loads, factor=1.0, **named):
    T = factor * sum(loads)
    return T


def product(a, b):
    return a * b


def formatted(x):
    # hc: -f .1f
    y = x / 3
    return y


def hidden_steps(x):
    # hc: -i
    k = 2
    # hc: -s
    y = k * x
    return y


class Beam:
    def __init__(self, L):
        self.L = L

    def moment(self, w):
        M = w * self.L**2 / 8
        return M
