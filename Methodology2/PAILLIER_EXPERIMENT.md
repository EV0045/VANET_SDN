# Paillier Privacy-Preserving Trust Aggregation

## Objective

Evaluate Paillier encryption as a separate privacy component for aggregating trust-related penalty values in the SDN-based VANET project.

## Cryptographic Operations

For public key N = pq, encryption uses:

c = (1 + N)^m * r^N mod N^2

where m is the message and r is a random integer coprime to N.

Decryption uses the private value phi(N):

m_hat = ((c^phi(N) mod N^2) - 1) / N

m = m_hat * inverse(phi(N), N) mod N

Ciphertexts can be multiplied modulo N^2 to add their underlying messages modulo N.

## Trust Aggregation Test

The test aggregated the integer penalties:

- 40
- 40
- 20

The decrypted aggregate was 100. With a scale factor of 100, the aggregate penalty was 1.0.

Result: PASS.

## Measured Benchmarks (2048-bit Key & Multi-Key Comparison)

All measurements in `Methodology2/results/` were executed using realistic **2048-bit** Paillier keys (4096-bit $N^2$ ciphertext modulus) via the pure-Python stdlib implementation (`paillier_crypto.py`), alongside a 256/1024/2048-bit scaling comparison (`paillier_keysize_comparison.csv`).

### Single-Key Micro-Benchmark (2048-bit, 20 iterations — `paillier_benchmark.csv`)

| Metric | Measured result |
|---|---:|
| Key size | 2048 bits |
| Key generation | 6,197.945 ms |
| Average encryption | 706.985 ms |
| Average decryption | 539.225 ms |
| Average homomorphic addition | 0.092 ms |
| Correctness checks | PASS |

### Key-Size Scaling (`paillier_keysize_comparison.csv`, 20 iterations each)

| Requested bits | Actual modulus bits | Keygen (ms) | Avg encrypt (ms) | Avg decrypt (ms) | Avg homomorphic add (ms) |
|---:|---:|---:|---:|---:|---:|
| 256 | 256 | 9.227 | 0.832 | 0.850 | 0.004 |
| 1024 | 1024 | 222.897 | 42.054 | 80.372 | 0.053 |
| 2048 | 2047 | 8,965.444 | 502.510 | 491.103 | 0.678 |

### Multi-Observer Scaling at 2048-bit (`multi_observer_benchmark.csv`)

| Observers | Sequential encryption total (ms) | Homomorphic aggregation (ms) | Authority decryption (ms) | Total penalty | Correctness |
|---:|---:|---:|---:|---:|:---:|
| 1 | 315.644 | 0.008 | 757.267 | 10 | PASS |
| 3 | 1,903.595 | 0.912 | 629.222 | 30 | PASS |
| 5 | 2,978.272 | 4.373 | 617.352 | 50 | PASS |
| 10 | 5,651.591 | 3.669 | 595.203 | 100 | PASS |
| 20 | 10,510.455 | 7.816 | 548.646 | 200 | PASS |

Note that in a distributed VANET deployment, each RSU/observer encrypts its own score independently in parallel (~0.5–0.7 s in pure Python, or <5 ms with GMP/C bindings), the aggregator combines 20 ciphertexts in **7.82 ms** without secret keys, and the authority performs **a single decryption (~0.55 s)** regardless of observer count.

## Relationship to the DoS Defense

This experiment is a separate cryptographic proof of concept. Paillier encryption has not yet been integrated into the live Ryu controller or its detection and mitigation stages.

The current experiment demonstrates encrypted integer aggregation. It does not establish that encrypted trust aggregation improves attack detection or network performance.

## Limitations and Future Work

- Use a well-reviewed cryptographic implementation and appropriately sized keys before making security claims.
- Repeat benchmarks across multiple runs and key sizes.
- Define how multiple vehicles or observers generate and validate trust contributions.
- Design and test integration with the Ryu controller separately.
- Evaluate end-to-end processing overhead before comparing network performance.
