from pathlib import Path


def load_text_file(file_path):
    text = Path(file_path).read_text(encoding='utf-8')
    normalized = ' '.join(line.strip() for line in text.splitlines() if line.strip())
    return normalized[:160]
