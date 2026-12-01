r"""In-Resolve video fade via a Fusion comp on a timeline clip.

Ported from the operator's proven `fade_and_queue.py` (Resolve Fusion/Scripts/
Utility). The Resolve scripting API has no clip-fade primitive, so a fade is built
in Fusion: insert a black Background + a Merge between the clip's source and its
MediaOut, then keyframe the Merge's Blend (0 -> 1 fade-in, 1 -> 0 fade-out).

CRITICAL - the comp.Lock() trap:
  On Resolve 20.3, keyframes/modifiers added to a Fusion comp while the comp is
  Lock()'d are stored as data but NEVER evaluated by the render engine (the clip
  renders with no fade, yet GetInput reads the values back fine). This module
  therefore NEVER locks the comp. Do not add comp.Lock()/Unlock() around the node
  edits - it silently breaks every fade.
"""
from typing import Any


def input_by_name(tool: Any, name: str) -> Any:
    for inp in (tool.GetInputList() or {}).values():
        attrs = inp.GetAttrs()
        if attrs and attrs.get("INPS_Name") == name:
            return inp
    return None


def get_comp(item: Any) -> Any:
    comp = None
    if (item.GetFusionCompCount() or 0) > 0:
        comp = item.GetFusionCompByIndex(1)
    if comp is None:
        comp = item.AddFusionComp()
    if comp is None:
        raise RuntimeError("clip has no Fusion comp and none could be added")
    return comp


def ensure_structure(item: Any) -> None:
    """Insert AutoFadeBG (black) + AutoFadeMerge between source and MediaOut. No lock."""
    comp = get_comp(item)
    if comp.FindTool("AutoFadeMerge") is not None:
        return
    media_out = comp.FindToolByID("MediaOut")
    if media_out is None:
        raise RuntimeError("MediaOut not found")
    out_input = input_by_name(media_out, "Input")
    upstream = out_input.GetConnectedOutput()
    if upstream is None:
        media_in = comp.FindToolByID("MediaIn")
        if media_in is None:
            raise RuntimeError("nothing feeds MediaOut")
        upstream = media_in.FindMainOutput(1)

    bg = comp.AddTool("Background", -32768, -32768)
    bg.SetAttrs({"TOOLS_Name": "AutoFadeBG"})
    bg.SetInput("UseFrameFormatSettings", 1)
    bg.SetInput("TopLeftRed", 0.0)
    bg.SetInput("TopLeftGreen", 0.0)
    bg.SetInput("TopLeftBlue", 0.0)
    bg.SetInput("TopLeftAlpha", 1.0)
    merge = comp.AddTool("Merge", -32768, -32768)
    merge.SetAttrs({"TOOLS_Name": "AutoFadeMerge"})
    input_by_name(merge, "Background").ConnectTo(bg.FindMainOutput(1))
    input_by_name(merge, "Foreground").ConnectTo(upstream)
    out_input.ConnectTo(merge.FindMainOutput(1))


def animate(item: Any, fade_in: int, fade_out: int) -> None:
    """Key the Merge.Blend. fade_in/out are frame counts; 0 means no fade on that
    end (Blend stays 1). Both 0 => clip fully visible, no fade. Never locks."""
    ensure_structure(item)
    comp = get_comp(item)
    merge = comp.FindTool("AutoFadeMerge")
    last = int(comp.GetAttrs()["COMPN_RenderEnd"])

    blend_in = input_by_name(merge, "Blend")
    blend_in.SetExpression(None)
    old = comp.FindTool("AutoFadeMergeBlend")
    if old is not None:
        old.Delete()

    if fade_in <= 0 and fade_out <= 0:
        merge.SetInput("Blend", 1.0)  # static, fully visible
        return

    merge.SetInput("Blend", 1.0)
    merge.AddModifier("Blend", "BezierSpline")
    merge.SetInput("Blend", 0.0 if fade_in > 0 else 1.0, 0)
    if fade_in > 0:
        merge.SetInput("Blend", 1.0, fade_in)
    if fade_out > 0:
        merge.SetInput("Blend", 1.0, last - fade_out)
    merge.SetInput("Blend", 0.0 if fade_out > 0 else 1.0, last)


def fade_frames(item: Any, fps: float, fade_seconds: float) -> int:
    """Fade length in frames for this clip: the requested seconds, capped so a short
    clip cannot fade longer than half its own duration."""
    dur = int(item.GetDuration())
    want = max(1, round(fade_seconds * fps))
    return min(want, max(1, (dur - 1) // 2))
