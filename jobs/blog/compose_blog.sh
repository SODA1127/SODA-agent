#!/bin/bash

# Jetpack Compose Internals 블로그 글 자동 작성 및 이미지 추출 스크립트
# 가이드라인: 
# 1. ImageMagick을 사용하여 투명 배경을 흰색으로 합성 (magick ... -background white -alpha remove -flatten)
# 2. 메타데이터(description, introduction 등)는 SODA1127 블로그 표준 규격을 준수
# 3. 썸네일은 고정 URL(https://imgur.com/o8Jk4Is.png) 사용

set -e

export LANG=ko_KR.UTF-8
export LC_ALL=ko_KR.UTF-8

# 경로 설정
BLOG_DIR="$HOME/Desktop/blog/soda1127.github.io"
PDF_FILE="/Users/leekijung/Library/Mobile Documents/iCloud~com~apple~iBooks/Documents/Jetpack Compose Internals.pdf"
POSTS_DIR="$BLOG_DIR/_posts"
ASSETS_DIR="$BLOG_DIR/assets/img/compose-internals"
LOG_DIR="$HOME/clawdbot"
FIXED_THUMBNAIL="https://imgur.com/o8Jk4Is.png"
DATE=$(date +"%Y-%m-%d")

mkdir -p "$LOG_DIR"

echo "[$(date)] 블로그 자동화 프로세스 시작..."

# 1. 마지막 챕터 확인
LAST_CHAPTER=$(ls "$POSTS_DIR" | grep -E "202.*jetpack-compose-internals-[0-9]{2}" | tail -n1 | grep -oE "[0-9]{2}-" | head -n1 | cut -d- -f1 | sed 's/^0//')
[ -z "$LAST_CHAPTER" ] && LAST_CHAPTER=0

NEXT_CHAPTER=$((LAST_CHAPTER + 1))
CHAPTER_STR=$(printf "%02d" $NEXT_CHAPTER)

echo "[*] 이번 분석 챕터: $NEXT_CHAPTER"

# 2. 이미지 추출 및 가공
CHAPTER_DIR="$ASSETS_DIR/chapter$CHAPTER_STR"
mkdir -p "$CHAPTER_DIR"
TEMP_IMG_DIR="/tmp/compose_auto_$$"
mkdir -p "$TEMP_IMG_DIR"

echo "[*] PDF에서 이미지 추출 중..."
pdfimages -png -f 141 -l 170 "$PDF_FILE" "$TEMP_IMG_DIR/img"

echo "[*] ImageMagick 가이드라인 적용: 흰색 배경 합성..."
for f in "$TEMP_IMG_DIR"/*.png; do
    [ -f "$f" ] || continue
    magick "$f" -background white -alpha remove -flatten "$CHAPTER_DIR/$(basename "$f")"
done

rm -rf "$TEMP_IMG_DIR"

# 3. 포스트 파일 생성 (가이드라인: 6장 스타일 메타데이터 준수)
POST_FILENAME="${DATE}-jetpack-compose-internals-${CHAPTER_STR}-auto-generated.md"
POST_PATH="$POSTS_DIR/$POST_FILENAME"

if [ ! -f "$POST_PATH" ]; then
    echo "[*] 포스트 가이드라인에 맞춰 파일 생성 중..."
    cat <<EOF > "$POST_PATH"
---
layout: post
title: "Jetpack Compose Internals - $NEXT_CHAPTER장. [Title Needs Update]"
description: Compose Internals $NEXT_CHAPTER장에 대한 내부 동작 원리를 정리합니다.
image: '$FIXED_THUMBNAIL'
category: 'programming'
date: $DATE 13:00:00
tags:
- kotlin
- android
- jetpack compose
- compose internals
introduction: $NEXT_CHAPTER장에서는 Compose의 핵심 메커니즘인 [Topic]에 대해 깊이 있게 다룹니다.
twitter_text: Jetpack Compose Internals $NEXT_CHAPTER장 요약 정리.
---

# $NEXT_CHAPTER장. [Title]

(내용을 입력하세요.)

![Image]({{ site.baseurl }}/assets/img/compose-internals/chapter$CHAPTER_STR/img-000.png)

EOF
fi

# 4. Git 푸시
cd "$BLOG_DIR"
git remote set-url origin git@github.com:SODA1127/soda1127.github.io.git
git add .
git commit -m "Automated update for Chapter $CHAPTER_STR (Standard Guidelines Applied)" || echo "No changes"
git push origin master || echo "Push failed"

echo "[$(date)] 블로그 자동화 프로세스 완료"
