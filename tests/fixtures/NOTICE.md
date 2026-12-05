# Test fixtures: source and terms

The JSON files in this folder are answers of the CFTC Public Reporting
Environment API (<https://publicreporting.cftc.gov>), fetched in 2026.

Source: U.S. Commodity Futures Trading Commission, Commitments of Traders
reports, Public Reporting Environment (publicreporting.cftc.gov).

The CFTC [web policy](https://www.cftc.gov/WebPolicy/index.htm) (read 5
December 2026) places government information on its website in the public
domain and allows it to be freely distributed and copied, with acknowledgement
of the CFTC. These files are reproduced on that basis; the MIT License of this
repository covers the code, not these data.

The files were trimmed to keep them small: rows for two report weeks, the
column metadata of each report family, and one market listing. Records and
fields were removed; the values kept are as the API returned them.
