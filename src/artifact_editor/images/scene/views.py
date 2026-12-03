import os
from artifact_editor.characters import characters
import logger

from artifact_editor.images import images

from . import htmx, scene

from flask import (
    Blueprint,
    request,
    make_response,
    g,
)


log = logger.log(__name__)

bp = Blueprint(
    'scene', 
    __name__,
    template_folder=os.path.join(
        os.path.dirname(__file__),
        "templates"
    ),
)


##
## Scene Panel Actions
##

# Setting
@bp.route("generate_setting", methods=["POST"])
def generate_setting(image_index=0):
    """Generate a setting for this image."""
    image_xml = g.chapter.get_xml().findAll("image")[image_index]

    images.generate_metadata_setting(image_xml, force=True)
    g.chapter.save_image(image_xml)

    return htmx.setting(g.chapter, image_xml)


@bp.route("generate_pose", methods=["POST"])
def generate_pose(image_index=0):
    """Generate a pose for a character in this image."""
    image_xml = g.chapter.get_xml().findAll("image")[image_index]

    character = request.form["character"]
    pose = scene.generate_character_pose(image_xml, character)
    if pose:
        image_xml.attrs["pose"] = pose
        g.chapter.save_image(image_xml)

    return htmx.character_pose_selector(g.chapter, image_xml, character, pose)


@bp.route("previous_setting", methods=["PUT"])
def previous_setting(image_index=0):
    """Borrow the setting from a previous image."""
    all_images = g.chapter.get_xml().findAll("image")
    # the image we are updating
    image_xml = all_images[image_index]

    # the image we are borrowing from
    previous_index = int(request.args.get("previous_index", 0))
    previous_image = all_images[previous_index]

    image_xml.attrs["setting"] = previous_image.attrs.get("setting", "")
    g.chapter.save_image(image_xml)
    return htmx.setting(g.chapter, image_xml)


@bp.route("save_setting", methods=["PUT"])
def save_setting(image_index=0):
    log.info(f"{request.form}")
    image_xml = g.chapter.get_xml().findAll("image")[image_index]

    image_xml.attrs["setting"] = request.form["setting"]
    g.chapter.save_image(image_xml)

    return htmx.setting(g.chapter, image_xml)


# Time Of Day
@bp.route("tod", methods=["POST"])
def generate_tod(image_index=0):
    image_xml = g.chapter.get_image(image_index)

    from artifact_editor.chapter.scenes import active_scene, generate_time_of_day
    current_scene = active_scene(image_xml)
    if current_scene is None:
        return "Add a Scene panel to set the time of day.", 400
    generate_time_of_day(g.chapter, current_scene)

    return htmx.tod(g.chapter, image_xml)


@bp.route("tod", methods=["PUT"])
def save_tod(image_index=0):
    log.info(f"{request.form}")
    image_xml = g.chapter.get_image(image_index)

    from artifact_editor.chapter.scenes import active_scene, save_time_of_day
    current_scene = active_scene(image_xml)
    if current_scene is None:
        return "Add a Scene panel to set the time of day.", 400
    try:
        save_time_of_day(current_scene, request.form["tod"])
    except ValueError as error:
        return str(error), 400
    g.chapter.save_scene(current_scene)
    return htmx.tod(g.chapter, image_xml)


# Mood
@bp.route("save_mood", methods=["PUT"])
def save_mood(image_index=0):
    """
    Mood as an attribute of the image isn't quite right
    """
    log.info(f"{request.form}")
    image_xml = g.chapter.get_xml().findAll("image")[image_index]
    image_xml.attrs["mood"] = request.form["mood"]
    g.chapter.save_image(image_xml)

    return htmx.mood(g.chapter, image_index)


# Camera
@bp.route("camera", methods=["POST"])
def generate_camera(image_index=0):
    image_xml = g.chapter.get_image(image_index)

    scene.generate_camera(image_xml)
    g.chapter.save_image(image_xml)

    return htmx.camera_direction(g.chapter, image_xml)


@bp.route("camera", methods=["PUT"])
def save_camera(image_index=0):
    """
    The camera angle combobox has changed.  The new value is in the form data
    'camera' and must be one of the values in const.py CAMERA_CHOICES.  
    """
    log.info(f"{request.form}")
    image_xml = g.chapter.get_image(image_index)

    image_xml.attrs["camera"] = request.form["camera"]
    g.chapter.save_image(image_xml)

    return htmx.camera_direction(g.chapter, image_index)


@bp.route("lighting_<aspect>", methods=["PUT"])
def set_lighting(image_index, aspect):
    """
    One of the lighting aspect comboboxes has changed.
    The Form Data we expect is:
    
    lighting_{aspect}: the new value for this aspect of lighting

    'value' and must be one of the values in the corresponding choices in const.py.  
    """
    log.info(f"{request.form}")
    image_index = int(image_index)
    image_xml = g.chapter.get_image(image_index)

    key = f"lighting_{aspect}"

    from artifact_editor.chapter.scenes import active_scene, save_lighting
    current_scene = active_scene(image_xml)
    if current_scene is None:
        return "Add a Scene panel to set lighting.", 400
    value = request.form[key]
    try:
        save_lighting(current_scene, {aspect: value})
    except ValueError as error:
        return str(error), 400
    g.chapter.save_scene(current_scene)

    # this is an hx-swap='none', there isn't anything the UI cares about other than success.
    return "", 200

@bp.route("lighting", methods=["POST"])
def generate_lighting(image_index=0):
    image_xml = g.chapter.get_image(image_index)

    from artifact_editor.chapter.scenes import active_scene, generate_lighting as generate_scene_lighting
    current_scene = active_scene(image_xml)
    if current_scene is None:
        return "Add a Scene panel to set lighting.", 400
    generate_scene_lighting(g.chapter, current_scene)

    return htmx.camera_lighting(
        chapter=g.chapter,
        image_xml=image_xml,
    ), 200

# Scene Characters
def _update_scene_characters(chapter, image_xml, selected):
    """Keep focus on a character that is still present in the image."""
    records = characters.get_all_characters(chapter)

    def identity(name):
        return characters.resolve_character_tag(records, name) or name.strip()

    selected_tags = {identity(name) for name in selected if name.strip()}
    focus = image_xml.get('focus_character', '')
    focus_tag = identity(focus) if focus else ''
    image_xml['scene_characters'] = ','.join(selected)
    if focus:
        if focus_tag in selected_tags:
            image_xml['focus_character'] = focus_tag
        else:
            image_xml.attrs.pop('focus_character', None)


@bp.route("characters", methods=["PUT"])
def save_scene_characters(image_index=0):
    """
    The scene characters input has changed.  The new value is in the form data
    'scene_characters' and is a comma-separated list of character tags.
    """
    log.info(f"{request.form}")
    image_xml = g.chapter.get_image(image_index)

    # if the key is "scene_characters", we want to join the values with a comma
    # otherwise, we just want the first value
    scene_characters = request.form.getlist("scene_characters")
    
    log.info(f"Processing scene_characters={scene_characters}")
    _update_scene_characters(g.chapter, image_xml, scene_characters)

    g.chapter.save_image(image_xml)

    return (htmx.characters_section(g.chapter, image_xml)
            + htmx.focus_character(g.chapter, image_xml, oob=True))


@bp.route("characters", methods=["POST"])
def generate_scene_characters(image_index=0):
    image_xml = g.chapter.get_image(image_index)
    
    scene_characters = scene.generate_scene_characters(g.chapter, image_xml)
    log.info(f"Scene characters: {scene_characters}")

    if scene_characters is not None:
        _update_scene_characters(g.chapter, image_xml, scene_characters)
        g.chapter.save_image(image_xml)

    return (htmx.characters_section(g.chapter, image_xml)
            + htmx.focus_character(g.chapter, image_xml, oob=True))

#
# Character Description Actions
#
# POST /Aesop/Fables/0021/images/15/actions/generate_character_description
@bp.route("generate_character_description", methods=["POST"])
def generate_character_description(image_index=0):
    """
    We want the character description for this particular image which
    may be different from the full chapter character description.
    """
    image_index = int(image_index)
    image_xml = g.chapter.get_image(image_index)
    
    character_tag = request.form["character"]

    character_dict = characters.get_character(g.chapter, character_tag)
    if not character_dict:
        return f"Character {character_tag} not found.", 400

    description = characters.generate_metadata_character_description(
        character_dict, image_xml, force=True
    )

    g.chapter.load_xml(force=True)
    image_xml = g.chapter.get_image(image_index)
    image_xml.attrs[f"{character_tag}_description"] = description
    g.chapter.save_image(image_xml)

    character = characters.get_character(g.chapter, character_tag)

    return htmx.character_description(
        g.chapter, character, image_xml
    ), 200


@bp.route("set_character_description", methods=["POST"])
def set_character_description(image_index):
    image_index = int(image_index)
    chapter = g.chapter

    log.info(f"{request.form}")

    character_tag = request.form.get("character")
    description = request.form.get(f"{character_tag}_description", "")

    if description == "":
        log.info(f"No description provided, using default for {character_tag}")
        description = characters.get_character(chapter, character_tag).get(
            "description", ""
        )

    log.info(f"Setting description for {character_tag} to {description}")

    image_xml = chapter.get_image(image_index)
    image_xml.attrs[f"{character_tag}_description"] = description
    chapter.save_image(image_xml)

    character = characters.get_character(chapter, character_tag)

    return htmx.character_description(chapter, character, image_xml), 200


@bp.route("copy_previous_character_description", methods=["POST"])
def copy_previous_character_description(image_index=0):
    image_index = int(image_index)
    image_xml = g.chapter.get_image(image_index)

    character_name = request.form.get("character", "").strip()

    if image_index > 0:
        prev_image = g.chapter.get_image(image_index - 1)

        previous_description = prev_image.attrs.get(f"{character_name}_description", "")
        if previous_description:
            log.info(f"Copying description for {character_name} from previous image")
            image_xml.attrs[f"{character_name}_description"] = previous_description
            log.info(f"Previous description: {previous_description}")
            g.chapter.save_image(image_xml)
        else:
            log.info(f"No description for {character_name} in previous image")

    return htmx.character_description(
        g.chapter,
        character=characters.get_character(g.chapter, character_name),
        image_xml=image_xml
    ), 200

#
# Character Pose Actions
#
@bp.route("set_character_pose", methods=["PUT"])
def set_character_pose(image_index):
    """
    expects 'character' and 'pose' in the form data.  
    
    The character is the tag of the character, e.g. 'alice'.  
    The pose is one of the values in const.py POSE_CHOICES.
    """
    chapter = g.chapter

    character = request.form.get("character")
    pose = request.form.get(f"{character}_pose", "")
    log.info(f"Setting pose for {character} to {pose}")

    image = g.chapter.get_xml().findAll("image")[image_index]
    image.attrs[f"{character}_pose"] = pose
    g.chapter.save_image(image)

    return htmx.character_pose_selector(g.chapter, image_index, character, pose)


@bp.route("generate_character_pose", methods=["POST"])
def generate_character_pose(image_index):
    """
    expects 'character' and 'pose' in the form data.  
    
    The character is the tag of the character, e.g. 'alice'.  
    The pose is one of the values in const.py POSE_CHOICES.
    """
    image_index = int(image_index) 
    character_tag = request.form.get("character")

    image_xml = g.chapter.get_image(image_index)
    image_xml.attrs[f"{character_tag}_pose"] = scene.generate_character_pose(image_xml, character_tag)
    g.chapter.save_image(image_xml)

    character = characters.get_character(g.chapter, character_tag)

    return htmx.character_pose_selector(
        g.chapter, character, image_xml
    )


#           /L.%20Frank%20Baum/The%20Marvelous%20Land%20of%20Oz/0001/image/3/action/Tip/set_location
# hx-post="                    /{chapterurl}/image/{image_index}/action/{character}/set_location"
@bp.route("set_location", methods=["POST"])
def set_character_location(image_index):
    image_index = int(image_index)
    chapter = g.chapter

    character = request.form.get("character")
    location = request.form.get("location")    
    
    image_xml = g.chapter.get_image(image_index)

    # if the key is "scene_characters", we want to join the values with a comma
    # otherwise, we just want the first value
    location = request.form.get("location", "")

    log.info(f"Processing {character}={location}")
    image_xml.attrs[f"{character}_location"] = location

    g.chapter.save_image(image_xml)

    return htmx.character_location_response(
        chapter=g.chapter,
        character=character,
        image_xml=image_xml,
    ), 200

@bp.route("regenerate_description", methods=["POST"])
def regenerate_description(image_index):
    image_xml = g.chapter.get_image(int(image_index))
    images.generate_image_description(image_xml, force=True, chapter=g.chapter)
    g.chapter.save_image(image_xml)
    return htmx.description(g.chapter, image_xml), 200


# update_description
@bp.route("update_description", methods=["POST"])
def update_description(image_index):
    """
    The description is a strong hint to the image generation workflow.
    """
    image_index = int(image_index)

    image_xml = g.chapter.get_image(image_index)

    description = request.form.get("description", "")
    image_xml.attrs["description"] = description
    g.chapter.save_image(image_xml)

    return htmx.description(g.chapter, image_xml), 200

# /{chapterurl}/images/{image_index}/actions/generate_character_action
@bp.route("generate_character_action", methods=["POST"])
def generate_character_action(image_index):
    log.info(f"{request.form}")
    image_index = int(image_index)

    image_xml = g.chapter.get_image(image_index)

    character_tag = request.form["character"]

    character_dict = characters.get_character(g.chapter, character_tag)
    if not character_dict:
        return f"Character {character_tag} not found.", 400

    images.generate_metadata_character_action(
        character_dict,
        image_xml,
        force=True,
    )


    g.chapter.save_image(image_xml)

    return htmx.character_action(g.chapter, character_dict, image_xml), 200


@bp.route("set_character_action", methods=["POST"])
def set_character_action(image_index=0):
    log.info(f"{request.form}")
    image_index = int(image_index)

    image_xml = g.chapter.get_image(image_index)
    character_tag = request.form["character"]
    action = request.form.get(f"{character_tag}_action", "")

    image_xml.attrs[f"{character_tag}_action"] = action
    g.chapter.save_image(image_xml)

    character = characters.get_character(g.chapter, character_tag)

    return htmx.character_action(g.chapter, character, image_xml), 200

@bp.route("set_character_motivation", methods=["POST"])
def set_character_motivation(image_index=0):
    log.info(f"{request.form}")
    image_index = int(image_index)

    image_xml = g.chapter.get_image(image_index)
    character_tag = request.form["character"]
    motivation = request.form.get(f"{character_tag}_motivation", "")

    image_xml.attrs[f"{character_tag}_motivation"] = motivation
    g.chapter.save_image(image_xml)

    character = characters.get_character(g.chapter, character_tag)

    return htmx.character_action(g.chapter, character, image_xml), 200

@bp.route("set_focus_character", methods=["POST"])
def set_focus_character(image_index=0):
    log.info(f"{request.form}")
    image_index = int(image_index)
    image_xml = g.chapter.get_image(image_index)

    image_xml.attrs["focus_character"] = request.form.get("focus_character", "")
    g.chapter.save_image(image_xml)

    return htmx.focus_character(
        g.chapter, image_xml
    ), 200


@bp.route("generate_focus_character", methods=["POST"])
def generate_focus_character(image_index=0):
    image_xml = g.chapter.get_image(int(image_index))
    scene.generate_focus_character(g.chapter, image_xml)
    g.chapter.save_image(image_xml)
    return htmx.focus_character(g.chapter, image_xml), 200


@bp.route("copy_from_previous", methods=["POST"])
def copy_from_previous(image_index=0):
    log.info(f"{request.form}")
    image_index = int(image_index)

    image_xml = g.chapter.get_image(image_index)
    paragraph = image_xml.find_parent("paragraph")
    
    if image_index > 0:
        prev_image = g.chapter.get_image(image_index - 1)
        for key in prev_image.attrs.keys():
            log.info("Considering %s=%s", key, prev_image.attrs[key])

            if key in [
                "style",
                "tod",
                "camera",
                "setting",
                "scene_characters",
                "scene_props",
                "meta_prompt",
            ]:
                log.info(f"Updating XML ({key})...")
                image_xml.attrs[key] = prev_image.attrs[key]

        # second pass for character-specific attributes so we can
        # sanitize against scene_characters.
        valid_characters = image_xml.attrs.get("scene_characters", "").split(",")
        for key in prev_image.attrs.keys():
            if (
                key.endswith("_pose")
                or key.endswith("_location")
                or key.endswith("_action")
            ):
                log.info(f"Updating character XML ({key})...")
                character_tag, _ = key.rsplit("_", 1)

                if (
                    "scene_characters" in image_xml.attrs
                    and character_tag in valid_characters
                ):
                    image_xml.attrs[key] = prev_image.attrs[key]
                else:
                    log.info(
                        f"Skipping {key} because {character_tag} is not in scene_characters ({image_xml.attrs.get('scene_characters', '')})"
                    )

            if key == "focus_character" and prev_image.attrs[key] in valid_characters:
                log.info(f"Updating focus_character XML ({key})...")
                image_xml.attrs[key] = prev_image.attrs[key]

        # third pass to clean up any now-invalid character attributes for characters not in scene_characters

        for key in list(image_xml.attrs.keys()):
            if (
                key.endswith("_pose")
                or key.endswith("_location")
                or key.endswith("_action")
            ):
                character_tag, _ = key.rsplit("_", 1)
                if character_tag not in valid_characters:
                    log.info(
                        f"Removing {key} because {character_tag} is not in scene_characters ({image_xml.attrs.get('scene_characters', '')})"
                    )
                    del image_xml.attrs[key]

    else:
        log.info(f"No previous image to copy from (image_index == {image_index}).")

    g.chapter.save_image(image_xml)

    response = make_response(
        htmx.image_strip_centerpiece(g.chapter, image_xml, default="image")
    )
    response.headers["HX-Refresh"] = "true"

    return response



@bp.route("props", methods=["PUT"])
def save_scene_props(image_index=0):
    from artifact_editor.props import props
    records = props.get_all_props(g.chapter)
    selected = list(dict.fromkeys(request.form.getlist("scene_props")))
    if any(tag not in records for tag in selected):
        return "Unknown prop", 400
    image_xml = g.chapter.get_image(image_index)
    image_xml.attrs["scene_props"] = ",".join(selected)
    g.chapter.save_image(image_xml)
    return htmx.scene_props(g.chapter, image_xml)
