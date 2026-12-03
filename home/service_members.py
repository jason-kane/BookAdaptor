"""Display metadata for Home's Compose service members; owned panels add their own."""
MEMBER_METADATA = {
    "home": {"name": "Home", "image": "polish.svg", "description": "Polish review desk."},
    "artifactserver": {"name": "Library", "image": "library.png", "description": "Book and video editor."},
    "glances": {"name": "Glances", "image": "glances.png", "description": "Monitor CPU, GPU, RAM, and disk usage."},
    "comfyui": {"name": "Comfy UI", "image": "comfyui.png", "description": "Image and workflow generation.", "path": "/", "port": 8188},
    "test": {"name": "Tests", "image": "pytest.png", "description": "Run the editor test suite."},
    "test_unit": {"name": "Unit tests", "image": "pytest.png", "description": "Python and JavaScript unit tests."},
    "test_ui": {"name": "UI tests", "image": "pytest.png", "description": "Real browser workflow tests."},
    "nginx": {"name": "Nginx", "image": "pytest.png", "description": "Shared web entry point and coverage reports.", "path": "/", "port": 80},
}
