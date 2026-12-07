import re
from datetime import datetime

import requests
from flask import current_app


class YouTubeService:
    def extract_video_id(self, url):
        if not url:
            return None
        patterns = (
            r"(?:youtube\.com\/watch\?.*v=)([A-Za-z0-9_-]{11})",
            r"(?:youtu\.be\/)([A-Za-z0-9_-]{11})",
            r"(?:youtube\.com\/(?:live|embed|shorts)\/)([A-Za-z0-9_-]{11})",
        )
        for pattern in patterns:
            match = re.search(pattern, url)
            if match:
                return match.group(1)
        return None

    def get_metadata(self, video_id):
        api_key = current_app.config["YOUTUBE_API_KEY"]
        if not api_key:
            return None
        try:
            response = requests.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={
                    "id": video_id,
                    "key": api_key,
                    "part": "snippet",
                    "maxResults": 1,
                },
                timeout=15,
            )
            response.raise_for_status()
            items = response.json().get("items", [])
            if not items:
                return None
            snippet = items[0]["snippet"]
            published = snippet.get("publishedAt")
            published_date = None
            if published:
                published_date = datetime.strptime(published[:10], "%Y-%m-%d").date()
            thumbnails = snippet.get("thumbnails", {})
            thumbnail = (
                thumbnails.get("maxres")
                or thumbnails.get("high")
                or thumbnails.get("default")
                or {}
            )
            return {
                "titulo": snippet.get("title", ""),
                "data_publicacao": published_date,
                "thumbnail": thumbnail.get("url"),
                "canal": snippet.get("channelTitle"),
            }
        except requests.RequestException:
            current_app.logger.exception("Falha ao consultar metadados do YouTube")
            return None
