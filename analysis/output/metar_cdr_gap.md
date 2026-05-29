# METAR vs Official Daily Max Gap Analysis

Gap = METAR integer max − IEM reported daily high (proxy for NWS CDR).
Positive gap = METAR overstates the official high.

**NOTE**: IEM data is used as a CDR proxy. For true NCEI GHCN-Daily TMAX,
set NCEI_CDO_TOKEN and verify GHCND station IDs in analysis/stations.yaml.

**NYC**: Settles on Central Park (KNYC) — confirmed. Station matches. Gap ≈ 0.

| City | ICAO | n | mean gap | std | p5 | median | p95 |
|------|------|---|----------|-----|-----|--------|-----|
| San Antonio          | KSAT | 1825 |  +2.489 | 2.993 |  -2 |   +3 |  +7 |
| Houston              | KHOU | 1825 |  +1.161 | 3.793 |  -5 |   +1 |  +7 |
| Las Vegas            | KLAS | 1825 |  +2.003 | 1.954 |  -1 |   +2 |  +5 |
| Atlanta              | KATL | 1825 |  -0.641 | 3.406 |  -6 |   -1 |  +5 |
| Denver               | KDEN | 1825 |  -2.014 | 5.101 |  -8 |   -3 |  +8 |
| Phoenix              | KPHX | 1825 |  -0.624 | 1.977 |  -4 |   -1 |  +2 |
| Austin               | KAUS | 1825 |  +1.918 | 3.150 |  -3 |   +2 |  +7 |
| Seattle              | KSEA | 1825 |  -2.235 | 3.402 |  -8 |   -2 |  +3 |
| Miami                | KMIA | 1825 |  -3.507 | 1.899 |  -6 |   -4 |  +0 |
| Boston               | KBOS | 1825 |  -1.119 | 4.258 |  -7 |   -2 |  +7 |
| Dallas               | KDFW | 1825 |  +0.661 | 3.323 |  -5 |   +1 |  +6 |
| Minneapolis          | KMSP | 1825 |  -0.869 | 2.802 |  -5 |   -1 |  +4 |
| LA                   | KLAX | 1825 |  +5.552 | 6.793 |  -4 |   +5 | +17 |
| San Francisco        | KSFO | 1825 |  +0.372 | 3.688 |  -5 |   +0 |  +7 |
| New Orleans          | KMSY | 1825 |  -2.712 | 2.512 |  -6 |   -3 |  +2 |
| Oklahoma City        | KOKC | 1825 |  +0.169 | 2.939 |  -4 |   +0 |  +5 |
| Philadelphia         | KPHL | 1825 |  -1.265 | 2.615 |  -6 |   -1 |  +3 |
| Chicago              | KMDW | 1825 |  +0.000 | 0.000 |  +0 |   +0 |  +0 |
| NYC                  | KNYC | 1825 |  +0.000 | 0.000 |  +0 |   +0 |  +0 |
| Washington DC        | KDCA | 1825 |  -1.310 | 2.465 |  -5 |   -1 |  +3 |