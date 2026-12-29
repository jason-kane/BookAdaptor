
import fcntl
import functools
from glob import glob
import json
import itertools
import math
import os
import shutil
import traceback
import time
from urllib.parse import quote

import fnv_hash_fast
import redis
from PIL import Image

# from artifact_editor.chapter.chapter import Chapter
import const
import logger
from artifact_editor.frames.frame_cache import (
    frame_is_current, invalidate_frame_metadata, save_frame_metadata,
)
from artifact_editor import (
    #images,
    tools,
    #typography,
    #video,
)
from text_to_image.registry import registry as t2i_registry

log = logger.log(__name__)


def publish_frame_completion(chapter, aspect, frame_index, identity=None):
    """Tell open chapter pages that a frame PNG finished saving."""
    try:
        from artifact_editor.cache import r
        from task_queue import FRAME_EVENTS

        if identity is None and hasattr(chapter, "title"):
            identity = {
                "author": getattr(chapter.author, "name", chapter.author),
                "title": chapter.title,
                "chapter_number": chapter.number if hasattr(chapter, "number") else chapter.chapter_number,
                "language": getattr(chapter, "language", "english"),
            }
        if identity is None:
            parts = str(chapter).strip("/").split("/")
            chapter_folder = parts.index("chapter")
            identity = {
                "author": parts[chapter_folder - 2],
                "title": parts[chapter_folder - 1],
                "chapter_number": int(parts[chapter_folder + 1]),
                "language": "english",
            }
        author = identity["author"]
        title = identity["title"]
        language = identity["language"]
        chapter_number = identity["chapter_number"]
        completed_at = time.time_ns()
        from artifact_editor.library.book_size import mark_dirty
        mark_dirty(r, author, title)
        url = (
            f"/library/{quote(author, safe='')}/{quote(title, safe='')}/"
            f"{int(chapter_number)}/{quote(language, safe='')}/frames/"
            f"{quote(aspect, safe='')}/{int(frame_index)}.png?v={completed_at}"
        )
        r.publish(FRAME_EVENTS, json.dumps({
            "state": "chapter_frame_complete",
            "author": author,
            "title": title,
            "chapter_number": int(chapter_number),
            "language": language,
            "aspect": aspect,
            "frame_index": int(frame_index),
            "url": url,
            "completed_at": completed_at,
        }))
    except Exception:
        # Redis notifications are an enhancement; a saved frame remains valid
        # if the browser notification service is temporarily unavailable.
        log.debug("Could not publish completed chapter frame", exc_info=True)


def wrap_with_full_traceback(func):
    """
    A decorator that wraps a function to capture and return the full traceback
    from a worker process.
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception as e:
            # Format the exception and traceback as a string
            tb_str = traceback.format_exc()
            # Raise a new exception in the parent with the full traceback
            raise Exception(f"Original exception in child process:\n{tb_str}") from e
    return wrapper


def ImageSafetyDanceOpen(image_pfn):
    """
    Open an image file with safety checks and logging.

    Bad images are removed.
    """
    imaginative_image = None

    with open(image_pfn + ".lock", "w") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX)

            imaginative_image = Image.open(image_pfn)
            imaginative_image.verify()
            
            imaginative_image = Image.open(image_pfn)
            imaginative_image.load()

        except OSError:
            log.error(
                "Failed to open imaginative image %s for frame",
                image_pfn,
            )
            os.unlink(image_pfn)
            return None
                    
        except SyntaxError as err:
            log.error(err)
            if os.path.exists(image_pfn):
                os.unlink(image_pfn)
            return None

        except AttributeError as err:
            log.error(err)
            if os.path.exists(image_pfn):
                os.unlink(image_pfn)
            return None

        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
    
    return imaginative_image


@wrap_with_full_traceback
def draw_frame(
    chapter,
    chapterdir,
    aspect,
    frame_fn,
    scroll_lock,
    first_frame_index,
    frame_index,
    max_frame_index,
    image_dict,
    previous_image_dict,
    animate_lock,
    paragraph_index,
    phrase_id,
    force=False,
    chapter_identity=None,
):
    """
    Oh what a ridiculous clusterfuck this is.

    chapterdir: filesystem path to the chapter this frame belongs to
    aspect: "widescreen" or "portrait"
    frame_fn: filename to save this frame to, including path
    scroll_lock: the scroll position of the text for this frame
    first_frame_index: the index of the first frame in the sequence
    frame_index: the index of the current frame
    max_frame_index: the index of the last frame in the sequence, used to time panning effects
    image_dict: dictionary containing image metadata
    previous_image_dict: dictionary containing metadata of the previous image, because... feature creep?
    animate_lock: lock for synchronizing animation
    paragraph_index: index of the paragraph in the chapter
    phrase_id: identifier for the phrase within the paragraph
    force: boolean flag to force redraw of the frame, this should be a deep enough poke that it is serious.
    
    The reason for all this var-spew, is that we've probably just gotten a hand-off to our own
    process.  
    """

    log.debug(f"{chapterdir=}")
    log.debug(f"{aspect=}")
    log.debug(f"{frame_fn=}")
    log.debug(f"{scroll_lock=}")
    log.debug(f"{first_frame_index=}")
    log.debug(f"{frame_index=}")
    log.debug(f"{max_frame_index=}")
    # log.info(f"{image_dict=}")
    log.debug(f"{previous_image_dict=}")
    log.debug(f"{animate_lock=}")
    log.debug(f"{paragraph_index=}")
    log.debug(f"{phrase_id=}")
    log.debug(f"{force=}")
    
    # real chapter object please and thank you.
    # chapter = Chapter.from_chapterdir(chapterdir)

    # Failure is not an option.
    success = False
    paragraphdir = image_dict["paragraph_dir"]

    # everything needs to self correct so the next pass works.
    G = const.GEOMETRY[aspect]

    failcount = 0
    while success is False and failcount < 6:
        failcount += 1
        try:
            log.debug(f'[{frame_index:08}] Top of frame persistence loop (attempt {failcount})')
            #chapter = typography.page_segment.Chapter(chapterdir, aspect=aspect)

            # image_dict is a grab-bag of metadata
            image_pfn = image_dict["image_pfn"]

            # if not os.path.exists(image_pfn):
            #     log.info(f'{image_pfn=} does not exist, checking for adjusted version')
            #     if os.path.exists(image_pfn + ".adj.png"):
            #         # a little sliver of  backwards compatibility
            #         shutil.copyfile(
            #             image_pfn + ".adj.png",
            #             image_pfn
            #         )
            #     else:
            #         log.info(f'No adjusted version found for {image_pfn=}')

            if not os.path.exists(image_pfn):
                raise FileNotFoundError(f"Image file {image_pfn} does not exist")

            ii_pfn = image_pfn
            
            # I don't know how we want to scale 'viewer' images.
            animate = image_dict.get("animate", "").split(",")  # prompt for animation

            # how do we transition from the previous image into this image?

            # the best sequence of scale/animate depends on which mode is selected.
            # things that are static should be scaled first, then animated.  Active scaling, like
            # vertical pan, should be done after the animation so that the animation is not distorted.

            image_cycle = []
            image_list = []

            # turns an arbitrary length string into a 32-bit integer
            # with a good enough distribution to make collisions unlikely.
            if "prompt" in image_dict and image_dict["prompt"]:
                image_tag = fnv_hash_fast.fnv1a_32(image_dict.get("prompt").encode("utf-8"))
            else:
                image_tag = "static"

            camera_frame_dir = os.path.join(
                const.LIBRARY_DIR,
                paragraphdir,
                "image_frames",
                f"image_{int(image_dict['index']):06d}"
            )
           
            transition_frame_dir = os.path.join(
                const.LIBRARY_DIR,
                chapterdir,
                "transitions",
                f"transition_{int(image_dict['index']):06d}",
            )

            transition_done = os.path.join(transition_frame_dir, "done.flag")
            os.makedirs(transition_frame_dir, exist_ok=True)

            if not os.path.exists(transition_done):
                # Transition frames are optional; a static cut has none.
                log.debug('No cached transition frames', frame_index=frame_index, transition_frame_dir=transition_frame_dir)
            else:
                log.debug(f"Transition frame {transition_frame_dir} already exist...")

            # adjusted image list, preferred.
            if os.path.exists(camera_frame_dir):
                log.debug("Expanding camera frames from %s", camera_frame_dir)
                image_list = tools.expand_dir(
                    os.path.join(
                        camera_frame_dir,
                        "frame_*.png"
                    ),
                )

            if os.path.exists(transition_frame_dir):
                log.debug("Expanding transition frames from %s", transition_frame_dir)
                transition_frames = sorted(
                    tools.expand_dir(
                        transition_frame_dir + "/*.png",
                        reverse=True,
                    )
                )

                if transition_frames and "done.flag" in transition_frames:
                    transition_frames.remove("done.flag")

            animation_frames = []
            from artifact_editor.images.animation_source import animation_reuse_allowed
            reuse_animation = animation_reuse_allowed(image_dict) and not image_dict.get('source_motion')
            for animation_frame_directory_name in sorted(glob(
                os.path.join(
                    const.LIBRARY_DIR,
                    paragraphdir,
                    "animation",
                    f"image_{int(image_dict['index']):06d}_*",
                )
            )) if reuse_animation else []:
                log.debug(f"Found animation frame directory: {animation_frame_directory_name}")
            
                if os.path.exists(animation_frame_directory_name):
                    animation_frames += tools.expand_dir(
                        os.path.join(animation_frame_directory_name, "*.png"), 
                        reverse=False
                    )

                    log.debug(
                        'Animation frames loaded:  %s', 
                        len(animation_frames)
                    )

            # # we ain't got nothin, but there is a video.. 
            # A same-stem MP4 may animate a still image regardless of its
            # extension. Replacing only ".png" left JPEG paths unchanged,
            # causing the still image itself to be treated as a video and
            # making the numbered-video search loop forever on JPEG inputs.
            image_stem = os.path.splitext(ii_pfn)[0]
            base_video_fn = image_stem + ".mp4"
            if reuse_animation and not animation_frames and os.path.exists(base_video_fn):
                # no frames.. but we have a video?  no problem.
                video_index = 0
                finding_frames = True

                while finding_frames:
                    animate_frame_dir = os.path.join(
                        const.LIBRARY_DIR,
                        paragraphdir,
                        "animation",
                        f"image_{int(image_dict['index']):06d}_{video_index:02d}",
                    )

                    if video_index == 0:
                        video_filename = base_video_fn
                    else:
                        video_filename = f"{image_stem}_{video_index:02d}.mp4"

                    if os.path.exists(video_filename):
                        log.debug(f"Animation video found for {video_filename}, extracting frames...")
                        os.makedirs(animate_frame_dir, exist_ok=True)
                        
                        tools.extract_frames(
                            video_filename,
                            animate_frame_dir
                        )
                        animation_frames += tools.expand_dir(
                            os.path.join(animate_frame_dir, "*.png"), 
                            reverse=False
                        )
                        log.debug(
                            'Animation frames extracted from video:  %s', 
                            len(animation_frames)
                        )

                        video_index += 1
                    else:
                        finding_frames = False
            
            # if not animation_frames and animate:
            #     log.info('No animation frame directory found: %s', animate_frame_dir)
                
            # a finite number of images for the transition from the previous
            # image then an endless back and forth looping of the animation image
            # log.info(
            #     f"image_cycle=chain({transition_frames}, itertools.cycle({image_list}, {animation_frames}))"
            # )
            # if we've got nothing, just throw the static image up.
            if image_list in [None, []] and animation_frames in [None, []]:
                # TODO: Optional zoom/pan effects for still images, without
                # requiring an image-to-video generation workflow.
                log.debug(f"Static image: {ii_pfn}")
                image_list = itertools.cycle(
                    [
                        ii_pfn,
                    ]
                )
                
                if image_list:
                    log.debug('Cycling static image')

            # we're rebuilding this whole image_cycle thing for _every_frame_?!            
            image_cycle = itertools.chain(
                transition_frames,
                itertools.chain(
                    image_list,
                    animation_frames,
                    itertools.cycle(
                        [None]
                    )
                )
            )

            # Resolve the exact animation/camera/static image before comparing
            # inputs, and before building text layers or composing a canvas.
            if image_dict.get("source_motion"):
                image_cycle = [image_dict["source_motion_image"]]
            last_image_pfn = None
            for i, image_pfn in enumerate(image_cycle):
                if image_pfn is None:
                    image_pfn = last_image_pfn
                if i >= frame_index - first_frame_index:
                    break
                last_image_pfn = image_pfn

            fullscreen = image_dict.get("fullscreen", False)
            citation = {}
            if image_dict.get('source_image'):
                from types import SimpleNamespace
                from pathlib import Path
                from artifact_editor.book.source import citation as source_citation
                book_root = Path(const.LIBRARY_DIR) / paragraphdir.split('/chapter/')[0]
                citation = source_citation(SimpleNamespace(bookdir=book_root), image_dict['source_image'])
            image_stat = os.stat(image_pfn)
            frame_inputs = {
                "text_source": "chapter-png",
                "text_revision": os.stat(os.path.join(
                    const.LIBRARY_DIR, chapter.chapterdir, chapter.language, "chapter-1.png"
                )).st_mtime_ns if not fullscreen else None,
                "rainbow_revision": os.stat(os.path.join(
                    const.LIBRARY_DIR, chapter.chapterdir, chapter.language, "chapter.rainbow-1.png"
                )).st_mtime_ns if not fullscreen else None,
                "frame_index": frame_index,
                "image_filename": os.path.basename(image_pfn),
                "image_path": os.path.abspath(image_pfn),
                "image_revision": image_stat.st_mtime_ns,
                "image_size": image_stat.st_size,
                "text_scroll_offset": scroll_lock,
                "phrase_id": phrase_id,
                "fullscreen": fullscreen,
                "mode": image_dict.get("mode", "fit-to-width"),
                "animate": image_dict.get("animate", ""),
                "first_frame_index": first_frame_index,
                "max_frame_index": max_frame_index,
                "source_motion": image_dict.get("source_motion"),
                "source_motion_target": list(G["SIZE"] if fullscreen else
                                             (const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT))
                if image_dict.get("source_motion") else None,
            }
            if image_dict.get('source_image'):
                frame_inputs['citation'] = citation
            if 'action_caption' in image_dict:
                frame_inputs.update(text_source='action-captions-v1', caption=image_dict['action_caption'])
            elif image_dict.get('full_frame'):
                frame_inputs['text_source'] = 'full-frame-v1'
            if not force and frame_is_current(frame_fn, frame_inputs):
                return
            invalidate_frame_metadata(frame_fn)

            motion_image = None
            if image_dict.get("source_motion"):
                from artifact_editor.images.source_motion import render_frame as render_source_frame

                progress = (frame_index - first_frame_index) / max(1, max_frame_index - first_frame_index)
                target = G["SIZE"] if fullscreen else (const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT)
                with Image.open(image_pfn) as illustration:
                    motion_image = render_source_frame(illustration, image_dict["source_motion"], progress, target)

            if not fullscreen:
                if scroll_lock is None:
                    log.error(
                        '[%06i] No scroll_lock set for non-fullscreen frame!  Invalid camera at index %s', 
                        frame_index,
                        image_dict["index"]
                    )
                    raise ValueError('No scroll_lock set for non-fullscreen frame!')

                log.debug('Finding text_image for phrase with id %s_%s', paragraph_index, phrase_id)
                # phrase_str = f"{paragraph_index}_{phrase_id}"
                phrase_xml = chapter.get_phrase(phrase_id)

                # text_image = typography.page_segment.from_offset(
                #     chapter=chapter,
                #     phrase_xml=phrase_xml,
                #     top_index=scroll_lock,
                #     force=force,
                # )
                text_image = chapter.get_highlighted_text_image(
                    phrase_xml=phrase_xml,
                    scroll_lock=scroll_lock,
                    force=force,
                    cache_only=True,
                )

                if text_image is None:
                    log.error(f"! Failed to generate text image for phrase {phrase_id} !")
                    raise Exception(f"Failed to generate text image for phrase {phrase_id}")
            else:
                log.debug('Fullscreen image, no text_image needed')

            if 'action_caption' in image_dict or image_dict.get('full_frame'):
                from PIL import ImageOps
                from artifact_editor.video.action_captions import overlay_caption

                if motion_image is not None:
                    canvas = motion_image.convert('RGBA')
                else:
                    with Image.open(image_pfn) as source:
                        canvas = ImageOps.fit(source.convert('RGBA'), G['SIZE'], Image.Resampling.LANCZOS)
                overlay_caption(canvas, image_dict.get('action_caption'), citation.get('show_citation'))
            elif aspect == "widescreen":
                log.debug('Creating widescreen canvas')
                # make an output dimensioned canvas
                canvas = Image.new("RGBA", size=(G["HSIZE"], G["VSIZE"]), color="black")

                mode = image_dict.get("mode", "fit-to-width")  # image scaling method

                log.debug(f"Using {image_pfn} as our imaginative image (Mode: {mode})")

                if not os.path.exists(image_pfn):
                    log.error(
                        "Imaginative Image %s does not exist, cannot draw frame %s",
                        image_pfn,
                        frame_index
                    )
                    continue

                try:
                    if motion_image is not None:
                        imaginative_image = motion_image
                        mode = "scale"
                    else:
                        imaginative_image = Image.open(image_pfn)
                        imaginative_image.verify()

                        imaginative_image = Image.open(image_pfn)
                        imaginative_image.load()
                except OSError as err:
                    log.error(
                        "Failed to open imaginative image for frame",
                        image_pfn=image_pfn,
                        frame_index=frame_index,
                        error=err,
                    )
                    # os.unlink(image_pfn)
                    continue

                except SyntaxError as err:
                    log.error(err)
                    if os.path.exists(image_pfn):
                        os.unlink(image_pfn)
                    continue
                
                changed = False
                try:
                    imaginative_image.load()
                except OSError:
                    log.error(
                        "Failed to load imaginative image %s for frame %s",
                        image_pfn,
                        frame_index
                    )
                    continue
                except SyntaxError as err:
                    log.error(err)
                    if os.path.exists(image_pfn):
                        os.unlink(image_pfn)
                    continue
                except AttributeError as err:
                    log.error(err)
                    if os.path.exists(image_pfn):
                        os.unlink(image_pfn)
                    continue

                if fullscreen:
                    x_offset = 0
                else:
                    # if we have text, put the image on the right
                    x_offset = G["HSIZE"] - const.IMG_TARGET_WIDTH

                if mode == "autopan":
                    mode = autopan(imaginative_image.size)

                if mode == "vpan":
                    changed = True
                    # vertical pan
                    # imaginative_image is too tall, so we are going to
                    # crop out a 1024x1024 section for an animated pan effect.
                    imaginative_image = vpan(
                        imaginative_image, 
                        first_frame=first_frame_index, 
                        this_frame=frame_index, 
                        last_frame=max_frame_index
                    )

                elif mode == "hpan":
                    changed = True
                    # horizontal pan imaginative_image is too short/wide, so we are going to
                    # resize to full screen height, then pan side-to-side across that image.
                    imaginative_image = hpan(
                        image_pfn,
                        imaginative_image, 
                        first_frame=first_frame_index, 
                        this_frame=frame_index, 
                        last_frame=max_frame_index
                    )

                # overwrite with the resized image

                if fullscreen:
                    # better have the right aspect ratio
                    if not changed and imaginative_image.size != G["SIZE"]:
                        log.debug(f"Resizing imaginative image from {imaginative_image.size} to {G['SIZE']}")
                        imaginative_image = imaginative_image.resize(G["SIZE"])

                    canvas.paste(
                        imaginative_image,
                        (0, 0),
                    )
                else:
                    if not changed and imaginative_image.size != (const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT):
                        imaginative_image = imaginative_image.resize(
                            (const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT))

                    # text on the left
                    canvas.paste(text_image, (0, 0))

                    # picture on the right
                    try:
                        canvas.paste(
                            imaginative_image,
                            (
                                x_offset, 
                                int((G["VSIZE"] - const.IMG_TARGET_HEIGHT) / 2)
                            ),
                        )
                    except OSError:
                        log.error(
                            "Failed to paste imaginative image onto canvas, "
                            "imaginative image size: %s, canvas size: %s",
                            imaginative_image.size,
                            canvas.size,
                        )
                        continue
                    except SyntaxError as err:
                        os.unlink(imaginative_image)
                        log.error(err)
                        continue

            elif aspect == "portrait":
                log.debug('Creating portrait canvas for frame')
                # make an output dimensioned canvas
                # gasps from gramps, hi gramps
                canvas = Image.new(
                    "RGBA", 
                    size=(G["HSIZE"], G["VSIZE"]), 
                    color="black"
                )

                mode = image_dict.get("mode", "fit-to-width")  # image scaling method

                imaginative_image = motion_image if motion_image is not None else ImageSafetyDanceOpen(image_pfn)
                if motion_image is not None:
                    mode = "scale"
                # imaginative_image = Image.open(image_pfn)
                # imaginative_image.load()
                
                if mode == "autopan":
                    mode = autopan(imaginative_image.size)

                if mode == "vpan":
                    # vertical pan
                    # imaginative_image is too tall, so we are going to
                    # crop out a section for an animated pan effect.
                    imaginative_image = vpan(
                        imaginative_image, 
                        first_frame=first_frame_index, 
                        this_frame=frame_index, 
                        last_frame=max_frame_index
                    )
                elif mode == "hpan":
                    imaginative_image = hpan(
                        image_pfn,
                        imaginative_image, 
                        first_frame=first_frame_index, 
                        this_frame=frame_index, 
                        last_frame=max_frame_index
                    )

                if fullscreen:
                    # grr, fullscreen == widescreen here
                    # and that is a tough nut.
                    canvas.paste(
                        imaginative_image,
                        (0, 0),
                    )
                else:
                    # place the imaginative image on the canvas.
                    # center it horizontally if there isn't alignment?
                    
                    # picture centered in the top image region
                    canvas.paste(
                        imaginative_image,
                        (
                            int((G["HSIZE"] - imaginative_image.width) / 2),
                            int((const.IMG_TARGET_HEIGHT - imaginative_image.height) / 2)
                        ),
                    )

                    # text on the bottom, centered
                    log.debug(
                        'Pasting text_image (%s) on canvas @ %sx%s',
                        text_image.size,
                        (canvas.width - text_image.width) // 2,
                        imaginative_image.height
                    )
                    
                    canvas.paste(
                        text_image,
                        (
                            (canvas.width - text_image.width) // 2,
                            const.IMG_TARGET_HEIGHT
                        )
                    )

            from artifact_editor.images.citation import overlay as overlay_citation
            overlay_citation(canvas, citation)
            canvas.save(frame_fn)
            save_frame_metadata(frame_fn, frame_inputs)
            log.debug(f"[{frame_index:08}/{max_frame_index:08}] Saved {frame_fn}")
            success = True
        except Exception as err:
            log.error(f"Error drawing frame {frame_index}: {err}")
            log.error(traceback.format_exc())
            success = False

    if not success:
        raise RuntimeError(f"Failed to draw frame {frame_index} after {failcount} attempts")
    publish_frame_completion(chapter, aspect, frame_index, chapter_identity)
    log.debug(f"[{frame_index:08}/{max_frame_index:08}] draw_frame() complete")


def hpan(image_pfn, imaginative_image, first_frame: int, this_frame:int, last_frame:int):
    vp_width, vp_height = imaginative_image.size

    if vp_height != const.IMG_TARGET_HEIGHT:
        if vp_height > const.IMG_TARGET_HEIGHT:
            # it's too big, thumbnail does the right thing
            imaginative_image.thumbnail((102400, const.IMG_TARGET_HEIGHT))
        else:        
            # the image is too small, we need to resize it up
            ratio = const.IMG_TARGET_HEIGHT / vp_height
            imaginative_image = imaginative_image.resize(
                (math.ceil(ratio * vp_width), math.ceil(ratio * vp_height))
            )
        vp_width, vp_height = imaginative_image.size


    pan_left = 0
    pan_distance = vp_width - const.IMG_TARGET_WIDTH
    per_frame_distance = pan_distance / max(1, last_frame - first_frame)

    pan_left += per_frame_distance * (this_frame - first_frame)

    imaginative_image = imaginative_image.crop(
        (pan_left, 0, pan_left + const.IMG_TARGET_WIDTH, const.IMG_TARGET_HEIGHT)
    )
    return imaginative_image


def vpan(imaginative_image, first_frame: int, this_frame:int, last_frame:int):
    vp_width, vp_height = imaginative_image.size
    if vp_width != const.IMG_TARGET_WIDTH:
        # height is adjusted to maintain aspect ratio
        imaginative_image.thumbnail((const.IMG_TARGET_WIDTH, 102400))
        vp_width, vp_height = imaginative_image.size

    pan_top = 0
    pan_distance = vp_height - const.IMG_TARGET_HEIGHT
    per_frame_distance = pan_distance / max(1, last_frame - first_frame)

    pan_top += per_frame_distance * (this_frame - first_frame)

    imaginative_image = imaginative_image.crop(
        (0, pan_top, const.IMG_TARGET_WIDTH, pan_top + const.IMG_TARGET_HEIGHT)
    )
    return imaginative_image


def autopan(imaginative_image_size):
    vp_width, vp_height = imaginative_image_size
    # given an image with these dimensions, should we pan vertically or horizontally?
    #
    # which dimension is closest (%) to correct?  We rescale in that direction and pan the other.
    if (vp_width / const.IMG_TARGET_WIDTH) > (
        vp_height / const.IMG_TARGET_HEIGHT
    ):
        # we want to scale the height, so we will pan horizontally
        return "hpan"
    else:
        return "vpan"
    

def clear_cache(chapter):
    # cache_key = f"segment:{chapter.key}:{phrase_xml.attrs['id']}:{segment_top}:{segment_top + SEGMENT_HEIGHT}"
    #for aspect in const.ALL_ASPECTS_LIST:
        # ps_chapter = typography.page_segment.Chapter(
        #     chapterdir=chapter.chapterdir,
        #     aspect=aspect,
        # )

    r = redis.Redis(host="redis")
    pattern = f"segment:{chapter.key}:*"
    for key in r.scan_iter(pattern):
        log.debug(f'Deleting cache key {key.decode("utf-8")}')
        r.delete(key)
