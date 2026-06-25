#!/usr/bin/env python3
"""
split_post.py – Split index_optimize.md into content_XX segments

Scans each post directory for index_optimize.md, finds local image references,
and produces content_01.md, content_02.png, content_03.md, ... in order.

Remote URLs (http/https) are left as-is in the surrounding text; only local
file references are extracted into separate image segments.

Usage:
  python split_post.py ./posts                     # all posts, skip existing
  python split_post.py ./posts --force             # overwrite content_XX files
  python split_post.py ./posts --one 2019/07/slug  # single post (for testing)
  python split_post.py ./posts -v                  # verbose output
"""

import os
import re
import sys
import shutil
import logging
import argparse
from pathlib import Path


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s  %(levelname)-8s  %(message)s',
    datefmt='%H:%M:%S',
)
log = logging.getLogger('split_post')

# Matches Markdown image syntax: ![alt](path)
_IMG_RE = re.compile(r'!\[([^\]]*)\]\(([^)]+)\)')


def split_post(post_dir: Path, force: bool = False) -> bool:
    """
    Split index_optimize.md into content_XX files.
    Returns True if the post was processed, False if skipped.
    """
    md_file = post_dir / 'index_optimize.md'
    if not md_file.exists():
        log.debug('  No index_optimize.md – skip: %s', post_dir.name)
        return False

    existing = sorted(post_dir.glob('content_*'))
    if existing and not force:
        log.debug('  Already split (%d files) – skip: %s', len(existing), post_dir.name)
        return False

    if force and existing:
        for f in existing:
            f.unlink()

    text = md_file.read_text(encoding='utf-8')
    segments = []
    cursor = 0

    for m in _IMG_RE.finditer(text):
        img_ref = m.group(2).strip()

        # Skip remote URLs — leave them inline in the text
        if img_ref.startswith(('http://', 'https://', '//')):
            continue

        # Resolve relative to post_dir
        img_path = (post_dir / img_ref).resolve()
        if not img_path.exists():
            log.warning('  Image not found, skipping: %s', img_ref)
            continue

        chunk = text[cursor:m.start()].strip()
        if chunk:
            segments.append(('text', chunk))

        segments.append(('image', img_path))
        cursor = m.end()

    tail = text[cursor:].strip()
    if tail:
        segments.append(('text', tail))

    if not segments:
        log.warning('  No content found – skip: %s', post_dir.name)
        return False

    for idx, (kind, data) in enumerate(segments, start=1):
        if kind == 'text':
            out = post_dir / f'content_{idx:02d}.md'
            out.write_text(data, encoding='utf-8')
        else:
            out = post_dir / f'content_{idx:02d}{data.suffix.lower()}'
            shutil.copy2(data, out)

    return True


def _collect_posts(posts_dir: Path) -> list:
    result = []
    for root, dirs, files in os.walk(posts_dir):
        dirs.sort()
        if 'index_optimize.md' in files:
            result.append(Path(root))
    return result


def main() -> None:
    p = argparse.ArgumentParser(
        prog='split_post',
        description='Split index_optimize.md into content_XX segments for md_to_csdn.',
    )
    p.add_argument('posts_dir',
                   help='Root directory containing YYYY/MM/slug post tree')
    p.add_argument('--one', metavar='REL_PATH',
                   help='Process a single post (relative path, e.g. 2019/07/slug)')
    p.add_argument('--force', action='store_true',
                   help='Overwrite existing content_XX files')
    p.add_argument('--verbose', '-v', action='store_true',
                   help='Show DEBUG-level messages')
    args = p.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    posts_dir = Path(args.posts_dir)
    if not posts_dir.is_dir():
        log.error('Directory not found: %s', posts_dir)
        sys.exit(1)

    # ── Single-post mode ──────────────────────────────────────────────────────
    if args.one:
        post_dir = (posts_dir / args.one.replace('/', os.sep)).resolve()
        if not post_dir.is_dir():
            log.error('Post directory not found: %s', post_dir)
            sys.exit(1)
        ok = split_post(post_dir, force=args.force)
        log.info('%s', 'Done.' if ok else 'Skipped (already split or empty).')
        return

    # ── Batch mode ────────────────────────────────────────────────────────────
    post_dirs = _collect_posts(posts_dir)
    total = len(post_dirs)
    mode = '(force-overwrite)' if args.force else '(skip existing)'
    log.info('Found %d posts with index_optimize.md  %s', total, mode)

    ok = skipped = errors = 0
    for i, post_dir in enumerate(post_dirs, 1):
        try:
            processed = split_post(post_dir, force=args.force)
            if processed:
                ok += 1
                if ok <= 3 or ok % 100 == 0:
                    pct = round(i / total * 100)
                    log.info('  [%d/%d  %d%%] %s', i, total, pct,
                             post_dir.relative_to(posts_dir))
            else:
                skipped += 1
        except Exception as e:
            errors += 1
            log.error('  FAIL %s – %s', post_dir.relative_to(posts_dir), e)

    log.info('Done – %d split, %d skipped, %d failed', ok, skipped, errors)


if __name__ == '__main__':
    main()
