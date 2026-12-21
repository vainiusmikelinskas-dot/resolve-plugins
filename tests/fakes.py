"""A small fake of the Resolve scripting objects: just what the plugins call. Attributes switch on failures."""
import math

from resolve_kit import fps_equal, normalise_fps


class FakeClip:
    def __init__(self, uid, name, path, fps="25", frames=500, kind="Video + Audio"):
        self.uid, self.name, self.kind = uid, name, kind
        self.props = {"File Path": str(path), "FPS": fps, "Frames": str(frames), "Type": kind}

    def GetUniqueId(self):
        return self.uid

    def GetName(self):
        return self.name

    def GetClipProperty(self, key=None):
        return dict(self.props) if key is None else self.props.get(key, "")


class FakeFolder:
    def __init__(self, name, clips=(), subs=()):
        self.name, self.clips, self.subs = name, list(clips), list(subs)

    def GetName(self):
        return self.name

    def GetClipList(self):
        return list(self.clips)

    def GetSubFolderList(self):
        return list(self.subs)


class FakeTextPlus:
    def __init__(self, drop_first_set):
        self.text, self.drop = "TEMPLATE", drop_first_set

    def SetInput(self, name, value):
        assert name == "StyledText"
        if self.drop:
            self.drop = False
        else:
            self.text = value

    def GetInput(self, name):
        assert name == "StyledText"
        return self.text


class FakeComp:
    def __init__(self, tools):
        self.tools = tools

    def GetToolList(self, selected, kind):
        assert kind == "TextPlus"
        return dict(enumerate(self.tools, 1))


class FakeItem:
    def __init__(self, info, tl):
        self.info, self.project = info, tl.project
        clip = info["mediaPoolItem"]
        n = info["endFrame"] - info["startFrame"]
        clip_fps = clip.props["FPS"] if clip else ""
        if clip_fps and not fps_equal(clip_fps, tl.fps):
            n = n * normalise_fps(tl.fps) / normalise_fps(clip_fps)
            n = math.floor(n) if self.project.floor_durations else round(n)
        self.start, self.duration = info["recordFrame"], n
        self.props, self.fades = {"AudioVolume": 0.0}, None
        self.comp = None
        if clip and clip.kind == "Fusion Title":
            self.duration -= self.project.short_titles
            self.start += self.project.title_offset
            self.comp = FakeComp([FakeTextPlus(self.project.drop_first_text)
                                  for _ in range(self.project.text_tools)])

    def GetName(self):
        return self.info["mediaPoolItem"].name if self.info["mediaPoolItem"] else "Title"

    def GetMediaPoolItem(self):
        return self.info["mediaPoolItem"]

    def GetSourceStartFrame(self):
        return self.info["startFrame"]

    def GetStart(self):
        return self.start

    def GetDuration(self):
        return self.duration

    def GetEnd(self):
        return self.start + self.duration

    def GetSpeed(self):
        return {"Percentage": self.info.get("speed", 100.0)}

    def GetFusionCompByIndex(self, index):
        return self.comp

    def SetProperty(self, key, value):
        if key != self.project.refuse_property:
            self.props[key] = value
        return True

    def GetProperty(self, key):
        return self.props.get(key)

    def SetFades(self, fades):
        self.fades = fades
        return True


class FakeTimeline:
    def __init__(self, project, name, start_frame=108000):
        self.project, self.name, self.start_frame = project, name, start_frame
        self.fps = project.new_timeline_fps or project.fps
        self.settings = {"useCustomSettings": "0"}
        self.tracks = {"video": {1: []}, "audio": {1: []}}

    def GetName(self):
        return self.name

    def SetName(self, name):
        if self.project.fail_rename:
            return False
        self.name = name
        return True

    def GetSetting(self, key):
        if key == "timelineFrameRate":
            return self.fps
        own = self.settings if self.settings["useCustomSettings"] == "1" else {}
        return own.get(key, self.project.settings.get(key, ""))

    def SetSetting(self, key, value):
        if self.project.fail_size and key.startswith("timelineResolution"):
            return False
        assert not any(self.tracks["video"].values()), "the size must be set before clips are placed"
        self.settings[key] = value
        return True

    def GetStartFrame(self):
        return self.start_frame

    def GetItemListInTrack(self, kind, index):
        return list(self.tracks[kind].get(index, []))

    def GetTrackCount(self, kind):
        return len(self.tracks[kind])

    def AddTrack(self, kind, sub=None):
        self.tracks[kind][len(self.tracks[kind]) + 1] = []
        return True

    def DeleteClips(self, items):
        self.project.deleted += items
        for track in self.tracks["video"], self.tracks["audio"]:
            for index in track:
                track[index] = [i for i in track[index] if i not in items]
        return True

    def add(self, clip, start, end, record, speed=100.0, track=1):
        """Test setup: put a clip on a timeline the user made."""
        info = {"mediaPoolItem": clip, "startFrame": start, "endFrame": end, "recordFrame": record, "speed": speed}
        self.tracks["video"].setdefault(track, []).append(FakeItem(info, self))


class FakePool:
    def __init__(self, project, root):
        self.project, self.root, self.folder = project, root, root

    def GetRootFolder(self):
        return self.root

    def GetCurrentFolder(self):
        return self.folder

    def SetCurrentFolder(self, folder):
        self.folder = folder
        return True

    def AddSubFolder(self, parent, name):
        self.folder = FakeFolder(name)
        parent.subs.append(self.folder)
        return self.folder

    def CreateEmptyTimeline(self, name):
        if name in [t.name for t in self.project.timelines]:
            return None
        tl = FakeTimeline(self.project, name)
        self.project.timelines.append(tl)
        return tl

    def ImportMedia(self, paths):
        clips = [FakeClip(f"import{len(self.folder.clips)}", str(p), p, fps=self.project.fps, kind="Audio")
                 for p in paths]
        self.folder.clips += clips
        return clips

    def AppendToTimeline(self, infos):
        tl = self.project.current
        self.project.appended.append((tl.name, [dict(i) for i in infos]))
        if self.project.fail_append:
            return []
        out = []
        for info in infos:
            clip, item = info["mediaPoolItem"], FakeItem(info, tl)
            kind = "audio" if info.get("mediaType") == 2 else "video"
            tl.tracks[kind].setdefault(info["trackIndex"], []).append(item)
            if kind == "video" and "Audio" in clip.kind:
                tl.tracks["audio"][1].append(FakeItem(info, tl))
            out.append(item)
        if self.project.switch_after_append:  # the user clicks another timeline
            self.project.current = self.project.switch_after_append
        return out


class FakeProject:
    def __init__(self, clips=(), fps="25", subs=()):
        self.fps = fps
        self.settings = {"timelineResolutionWidth": "1920", "timelineResolutionHeight": "1080"}
        self.timelines, self.current, self.appended, self.deleted = [], None, [], []
        self.new_timeline_fps = None
        self.fail_append = self.fail_rename = self.fail_size = self.ignore_switch = False
        self.floor_durations = self.drop_first_text = False
        self.short_titles, self.title_offset, self.text_tools = 0, 0, 1
        self.refuse_property = self.switch_after_append = None
        self.pool = FakePool(self, FakeFolder("Master", clips, subs))

    def GetName(self):
        return "Demo"

    def GetSetting(self, key):
        return self.fps if key == "timelineFrameRate" else self.settings.get(key, "")

    def GetMediaPool(self):
        return self.pool

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, i):
        return self.timelines[i - 1]

    def GetCurrentTimeline(self):
        return self.current

    def SetCurrentTimeline(self, tl):
        if not self.ignore_switch:
            self.current = tl
        return True

    def user_timeline(self, name="My edit"):
        """Test setup: a timeline the user made, open in Resolve."""
        self.current = FakeTimeline(self, name)
        self.timelines.append(self.current)
        return self.current


class FakeResolve:
    def __init__(self, project):
        self.project = project

    def GetProjectManager(self):
        return self

    def GetCurrentProject(self):
        return self.project

    def GetVersionString(self):
        return "21.1.0"
