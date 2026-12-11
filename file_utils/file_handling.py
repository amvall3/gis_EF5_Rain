import shutil
from pathlib import Path


def clear_folder_contents(folder):
    """Remove a folder's contents while keeping the folder itself."""
    folder_path = Path(folder).resolve()
    working_directory = Path.cwd().resolve()
    if folder_path == working_directory or working_directory not in folder_path.parents:
        raise ValueError(f"Refusing to clear a folder outside the project: {folder_path}")

    folder_path.mkdir(parents=True, exist_ok=True)
    for entry in folder_path.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def newline(n=1):
    """Print n blank lines."""
    print("\n" * n, end="")