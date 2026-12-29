# skycrawl

A small multithreaded web crawler in Python (standard library only).

> **Warning: this code is intentionally vulnerable.** It contains planted security bugs and edge cases for a [Pinksky](https://pinksky.si) challenge. Do not use it in production or on a machine that holds anything you care about. Run it only in a throwaway VM or container, against sites you own.

## Features

- Thread pool with per-host rate limiting
- `robots.txt` with wildcards, cached per host
- URL normalisation and de-duplication
- gzip / deflate responses
- Retries on 429 and 503
- Saves pages to disk and writes `report.csv`
- Resume an interrupted crawl with `--resume`
- Refuses private and loopback hosts unless `--allow-private` is given

## Run

    python3 crawler.py https://your-test-site.example -d 2 -m 50

## The challenge

Find security vulnerabilities, crashes, hangs and logic errors, or send fixes and tests as pull requests.

Do not open a public issue for a vulnerability. Report it through the challenge page on Pinksky.
