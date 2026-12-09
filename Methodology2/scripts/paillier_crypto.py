"""Paillier additively-homomorphic encryption (self-contained, stdlib only).

This is a *didactic* implementation used for privacy-preserving trust and
DoS-evidence aggregation in Methodology 2 (both standalone experiments and
Ryu controller integration). It is NOT a production cryptographic library.

Public API:

    is_prime(n)                    -> bool (stdlib Miller-Rabin)
    gen_random_prime(l)            -> random prime of decimal digit length l
    gen_r(n)                       -> random integer in [1, n) coprime to n
    key_gen(x, y, verbose=False)   -> (N, r) if x == "enc"
                                      (N, phi) if x == "dec"
                                      ((N, phi), (N, r)) if x == "both"
    encrypt(message, public_key)   -> ciphertext
    decrypt(ciphertext, private_key) -> message
    add_ciphertexts(a, b, public_key) -> ciphertext (adds plaintexts mod N)
    add_plaintext(ciphertext, k, public_key) -> ciphertext
    aggregate(ciphertexts, public_key) -> ciphertext
    encode(value, scale, n)        -> scaled/signed int encoding
    decode(message, scale, n)      -> inverse of encode

Key tuples:
    public_key  = (N, r)   (1-tuple (N,) is also accepted by all helpers)
    private_key = (N, phi)
"""

from __future__ import annotations

from math import gcd
from secrets import randbelow


# --- Primality (stdlib Miller-Rabin) --------------------------------------

_SMALL_PRIMES = (
    2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61,
    67, 71, 73, 79, 83, 89, 97,
)


def is_prime(n: int, rounds: int = 40) -> bool:
    """Miller-Rabin probabilistic primality test (stdlib only)."""
    if n < 2:
        return False
    for p in _SMALL_PRIMES:
        if n == p:
            return True
        if n % p == 0:
            return False

    # Write n - 1 as d * 2^s.
    d = n - 1
    s = 0
    while d % 2 == 0:
        d //= 2
        s += 1

    for _ in range(rounds):
        a = 2 + randbelow(n - 3)  # witness in [2, n - 2]
        x = pow(a, d, n)
        if x == 1 or x == n - 1:
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def gen_random_prime(l: int) -> int:
    """Generate a random prime with decimal digit length ``l``.

    Picks a random starting integer in ``[1 * 10**(l - 1), 9 * 10**(l - 1)]``
    and steps upward through odd candidates until ``is_prime(j)`` is True.
    """
    l = int(l)
    if l < 2:
        raise ValueError("Prime decimal digit length l must be >= 2")
    low = 1 * (10 ** (l - 1))
    high = 9 * (10 ** (l - 1))
    j = low + randbelow(high - low + 1)
    while True:
        if is_prime(j):
            return j
        if j % 2 == 0:
            j = j + 1
        else:
            j = j + 2


def gen_r(n: int) -> int:
    """Generate a random integer ``r`` in ``[1, n)`` coprime to ``n``."""
    if n < 3:
        raise ValueError("Modulus n must be >= 3")
    j = 1 + randbelow(n - 1)
    while True:
        if gcd(n, j) == 1:
            return j
        if j % 2 == 0:
            j = j + 1
        else:
            j = j + 2
        if j >= n:
            j = 1 + randbelow(n - 1)


def bits_to_digits(bits: int) -> int:
    """Convert an approximate bit length to an even decimal digit length ``y``."""
    if bits < 16:
        raise ValueError("bits must be >= 16")
    digits = max(4, int(round(bits * 0.30103)))
    if digits % 2 != 0:
        digits += 1
    return digits


# --- Key generation --------------------------------------------------------

def key_gen(x: str = "both", y: int = 20, verbose: bool = False):
    """Generate Paillier keys using decimal-length random primes ``p`` and ``q``.

    Parameters
    ----------
    x : {"enc", "dec", "both"}
        - ``"enc"``  returns ``(N, r)``
        - ``"dec"``  returns ``(N, phi)``
        - ``"both"`` returns ``((N, phi), (N, r))`` sharing the same ``N``
          so the private and public keys form a matching pair.
    y : int
        Total decimal digit length of ``N``; each prime ``p`` and ``q`` has
        decimal length ``l = y // 2`` (minimum ``y = 4``).
    verbose : bool
        If True, prints the generated parameters and primality/GCD checks.
    """
    if x not in ("enc", "dec", "both"):
        raise ValueError(
            f"Unsupported key_gen mode {x!r}; expected 'enc', 'dec', or 'both'"
        )
    y = int(y)
    if y < 4:
        raise ValueError("Total decimal digit length y must be >= 4")

    l = y // 2
    while True:
        p = gen_random_prime(l)
        q = gen_random_prime(l)
        if p == q:
            continue
        N = p * q
        phi = (p - 1) * (q - 1)
        if gcd(phi, N) == 1:
            break

    r = gen_r(N)

    if verbose:
        print("p = ", p, "\nIs p prime? Answer: ", is_prime(p), "\n")
        print("q = ", q, "\nIs q prime? Answer: ", is_prime(q), "\n")
        print("N = ", N, "\n")
        print("r = ", r, "\n")
        print("GCD(N, r) = ", gcd(r, N), "\n")
        print("phi = ", phi, "\n")
        print("GCD(N, phi) = ", gcd(phi, N), "\n")

    if x == "enc":
        return (N, r)
    if x == "dec":
        return (N, phi)
    return (N, phi), (N, r)


# --- Helpers ---------------------------------------------------------------

def _extract_n(public_key) -> int:
    """Extract modulus N from public_key ``(N, r)`` or ``(N,)``."""
    if not isinstance(public_key, tuple) or len(public_key) not in (1, 2):
        raise ValueError("public_key must be a tuple (N, r) or (N,)")
    return public_key[0]


# --- Core operations -------------------------------------------------------

def encrypt(message: int, public_key, r: int | None = None) -> int:
    """Encrypt an integer message in [0, N) under g = 1 + N.

    Generates a fresh blinding factor ``r = gen_r(N)`` per encryption unless
    an explicit ``r`` is provided, preserving semantic security.
    """
    n = _extract_n(public_key)
    if not isinstance(message, int) or isinstance(message, bool) or not 0 <= message < n:
        raise ValueError("Message must be an integer in [0, N)")

    if r is None:
        r = gen_r(n)
    elif not (1 <= r < n and gcd(r, n) == 1):
        raise ValueError("Blinding factor r must be in [1, N) and coprime to N")

    n_squared = n * n
    return (pow(1 + n, message, n_squared) * pow(r, n, n_squared)) % n_squared


def decrypt(ciphertext: int, private_key) -> int:
    """Decrypt a ciphertext back to its integer message."""
    n, phi = private_key
    n_squared = n * n

    if not 0 <= ciphertext < n_squared or gcd(ciphertext, n) != 1:
        raise ValueError("Invalid Paillier ciphertext")

    powered = pow(ciphertext, phi, n_squared)
    numerator = powered - 1
    if numerator % n != 0:
        raise ValueError("Ciphertext does not satisfy the decryption equation")

    message_factor = (numerator // n) % n
    return (message_factor * pow(phi, -1, n)) % n


def add_ciphertexts(ciphertext_a: int, ciphertext_b: int, public_key) -> int:
    """Homomorphically add two ciphertexts (adds their plaintexts mod N)."""
    n = _extract_n(public_key)
    n_squared = n * n
    return (ciphertext_a * ciphertext_b) % n_squared


# --- Added helpers for Methodology 2 --------------------------------------

def add_plaintext(ciphertext: int, constant: int, public_key) -> int:
    """Add a plaintext constant to an encrypted value (homomorphic)."""
    n = _extract_n(public_key)
    if not isinstance(constant, int) or isinstance(constant, bool) or not 0 <= constant < n:
        raise ValueError("Constant must be an integer in [0, N)")
    n_squared = n * n
    return (ciphertext * pow(1 + n, constant, n_squared)) % n_squared


def aggregate(ciphertexts, public_key) -> int:
    """Sum an iterable of ciphertexts. Empty input encrypts to 0 deterministically."""
    n = _extract_n(public_key)
    n_squared = n * n
    total = 1
    for ciphertext in ciphertexts:
        total = (total * ciphertext) % n_squared
    return total


def encode(value, scale: int, n: int) -> int:
    """Encode a (possibly negative, possibly fractional) value as an int in [0, N)."""
    if scale <= 0:
        raise ValueError("scale must be a positive integer")
    scaled = round(value * scale)
    if scaled >= 0:
        if scaled >= n:
            raise ValueError("encoded value out of range (too large for N)")
        return scaled
    neg = n + scaled
    if neg < 0:
        raise ValueError("encoded value out of range (too negative for N)")
    return neg


def decode(message: int, scale: int, n: int) -> float:
    """Inverse of :func:`encode`. Values above N/2 are interpreted as negative."""
    if scale <= 0:
        raise ValueError("scale must be a positive integer")
    if message > n // 2:
        message = message - n
    return message / scale
