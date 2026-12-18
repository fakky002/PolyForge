# polyforge_addon.py
# PolyForge - 3D Asset Optimizer & Multi-Exporter
# Compatible with Blender 5.1.2+
# Install via: Edit > Preferences > Add-ons > Install from Disk

bl_info = {
    "name": "PolyForge - 3D Asset Optimizer & Multi-Exporter",
    "author": "PolyForge",
    "version": (1, 0, 0),
    "blender": (5, 1, 0),
    "location": "3D Viewport > Sidebar (N-Panel) > PolyForge",
    "description": "Automated 3D asset optimizer, normal-map baking, and multi-format exporter for game-ready assets.",
    "category": "Import-Export",
}

import bpy
import bmesh
import os
import traceback
from bpy.props import (
    BoolProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
    EnumProperty,
    PointerProperty,
)
from bpy.types import PropertyGroup, Operator, Panel


# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

def log_info(msg):
    print(f"[PolyForge] {msg}")


def log_warn(msg):
    print(f"[PolyForge][WARN] {msg}")


def log_err(msg):
    print(f"[PolyForge][ERROR] {msg}")


def resolve_output_dir(raw_path):
    """Resolve Blender-relative (//) and absolute paths. Handle res:// gracefully."""
    if not raw_path:
        raw_path = "//exports/"
    raw_path = raw_path.strip()

    # If user provided a Godot res:// path, map it next to the .blend file when possible.
    if raw_path.startswith("res://"):
        sub = raw_path[len("res://"):].lstrip("/\\")
        blend_dir = bpy.path.abspath("//")
        if blend_dir and os.path.isdir(blend_dir):
            return os.path.normpath(os.path.join(blend_dir, sub))
        # No saved blend file: use a local folder under home as a safe fallback.
        return os.path.normpath(os.path.join(os.path.expanduser("~"), "PolyForge_Exports", sub))

    # Blender relative path
    if raw_path.startswith("//"):
        resolved = bpy.path.abspath(raw_path)
        return os.path.normpath(resolved)

    # Absolute or user-relative path
    return os.path.normpath(os.path.expanduser(raw_path))


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def get_target_meshes(context, props):
    if props.export_scope == 'SELECTED':
        objs = [o for o in context.selected_objects if o.type == 'MESH']
    else:
        view_layer = context.view_layer
        objs = [o for o in view_layer.objects if o.type == 'MESH' and o.visible_get()]
    # Return unique objects preserving order
    seen = set()
    result = []
    for o in objs:
        if o.name not in seen:
            seen.add(o.name)
            result.append(o)
    return result


def is_whitelisted(name, prefix_string):
    prefixes = [p.strip() for p in prefix_string.split(",") if p.strip()]
    for p in prefixes:
        if name.startswith(p):
            return True
    return False


def safe_mode_set(context, mode):
    try:
        if context.object and context.object.mode != mode:
            bpy.ops.object.mode_set(mode=mode)
    except Exception:
        try:
            bpy.ops.object.mode_set(mode=mode)
        except Exception as e:
            log_warn(f"Could not switch to mode {mode}: {e}")


def ensure_object_mode(context):
    try:
        if context.mode != 'OBJECT':
            if context.view_layer.objects.active is None:
                for o in context.view_layer.objects:
                    if o.type == 'MESH':
                        context.view_layer.objects.active = o
                        break
            if context.view_layer.objects.active is not None:
                bpy.ops.object.mode_set(mode='OBJECT')
    except Exception:
        pass


def count_tris(obj, depsgraph=None):
    """Count triangles of a mesh object. Uses evaluated mesh when depsgraph is provided."""
    try:
        if obj.type != 'MESH' or obj.data is None:
            return 0
        if depsgraph is not None:
            eval_obj = obj.evaluated_get(depsgraph)
            mesh = eval_obj.to_mesh()
            try:
                mesh.calc_loop_triangles()
                return len(mesh.loop_triangles)
            finally:
                eval_obj.to_mesh_clear()
        else:
            me = obj.data
            me.calc_loop_triangles()
            return len(me.loop_triangles)
    except Exception as e:
        log_warn(f"Could not count triangles for {obj.name}: {e}")
        try:
            return sum(max(0, len(p.vertices) - 2) for p in obj.data.polygons)
        except Exception:
            return 0


def total_tris(objects, depsgraph=None):
    return sum(count_tris(o, depsgraph=depsgraph) for o in objects)


def select_only(context, objects):
    for o in context.view_layer.objects:
        try:
            o.select_set(False)
        except Exception:
            pass
    for o in objects:
        try:
            o.select_set(True)
        except Exception:
            pass
    if objects:
        context.view_layer.objects.active = objects[0]


def get_parent_armature(obj):
    # Direct parent armature
    if obj.parent and obj.parent.type == 'ARMATURE':
        return obj.parent
    # Armature modifier
    for mod in getattr(obj, "modifiers", []):
        if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
            return mod.object
    return None


def apply_all_transforms(context, obj):
    select_only(context, [obj])
    context.view_layer.objects.active = obj
    try:
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
        return True
    except Exception as e:
        log_warn(f"Transform apply failed for {obj.name}: {e}")
        return False


def merge_by_distance_and_delete_loose(context, obj, threshold):
    select_only(context, [obj])
    context.view_layer.objects.active = obj
    safe_mode_set(context, 'EDIT')
    try:
        bpy.ops.mesh.select_all(action='SELECT')
        # Merge by distance (Blender 2.8+ / 4.x / 5.x)
        try:
            bpy.ops.mesh.merge_by_distance(threshold=threshold)
        except Exception:
            # Legacy fallback
            bpy.ops.mesh.remove_doubles(threshold=threshold)
        # Delete loose
        try:
            bpy.ops.mesh.delete_loose(use_verts=True, use_edges=True, use_faces=True)
        except Exception as e:
            log_warn(f"Delete loose failed for {obj.name}: {e}")
        safe_mode_set(context, 'OBJECT')
        return True
    except Exception as e:
        log_warn(f"Clean up failed for {obj.name}: {e}")
        try:
            safe_mode_set(context, 'OBJECT')
        except Exception:
            pass
        return False


def vertex_group_is_used_by_armature(obj, vg_name):
    """Check if a vertex group is referenced by an armature bone on this object."""
    for mod in getattr(obj, "modifiers", []):
        if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
            arm = mod.object.data
            if arm and vg_name in arm.bones:
                return True
    # Also check parent armature bones
    if obj.parent and obj.parent.type == 'ARMATURE':
        arm = obj.parent.data
        if arm and vg_name in arm.bones:
            return True
    return False


def vertex_group_has_weights(obj, vg_index):
    """Return True if any vertex has a non-zero weight in the given group."""
    me = obj.data
    if me is None:
        return False
    for v in me.vertices:
        for g in v.groups:
            if g.group == vg_index and g.weight > 0.0001:
                return True
    return False


def clean_vertex_groups_keep_protected(obj):
    """
    Remove empty/unused vertex groups, but ALWAYS keep groups starting with
    'mixamorig:' or 'PIN_'. Also keep groups that are used by an armature bone.
    """
    if obj.type != 'MESH':
        return 0
    removed = 0
    vg_names = [vg.name for vg in obj.vertex_groups]
    for name in vg_names:
        vg = obj.vertex_groups.get(name)
        if vg is None:
            continue
        # Mandatory keep: mixamorig: and PIN_
        if name.startswith("mixamorig:") or name.startswith("PIN_"):
            continue
        # Keep if used by armature bone
        if vertex_group_is_used_by_armature(obj, name):
            continue
        # Remove if empty (no weights)
        if not vertex_group_has_weights(obj, vg.index):
            try:
                obj.vertex_groups.remove(vg)
                removed += 1
            except Exception as e:
                log_warn(f"Could not remove vertex group '{name}' from {obj.name}: {e}")
    return removed


def ensure_uv_map(obj):
    """Ensure the mesh has a UV map; create a simple one if missing."""
    if obj.type != 'MESH' or obj.data is None:
        return False
    me = obj.data
    if me.uv_layers:
        return True
    try:
        select_only(bpy.context, [obj])
        bpy.context.view_layer.objects.active = obj
        safe_mode_set(bpy.context, 'EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        try:
            bpy.ops.uv.smart_project(angle_limit=66.0, island_margin=0.02)
        except Exception:
            try:
                bpy.ops.uv.lightmap_pack()
            except Exception:
                pass
        safe_mode_set(bpy.context, 'OBJECT')
        return bool(me.uv_layers)
    except Exception as e:
        log_warn(f"Could not create UV map for {obj.name}: {e}")
        try:
            safe_mode_set(bpy.context, 'OBJECT')
        except Exception:
            pass
        return bool(getattr(me, "uv_layers", None))


def get_or_create_principled_material(obj):
    """Ensure object has a material with a Principled BSDF and Output node. Returns (mat, principled, output)."""
    mat = None
    if obj.data.materials:
        for m in obj.data.materials:
            if m is not None:
                mat = m
                break
    if mat is None:
        mat = bpy.data.materials.new(name=f"{obj.name}_Material")
        mat.use_nodes = True
        if len(obj.data.materials) == 0:
            obj.data.materials.append(mat)
        else:
            obj.data.materials[0] = mat
    else:
        mat.use_nodes = True

    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    principled = None
    for n in nodes:
        if n.type == 'BSDF_PRINCIPLED':
            principled = n
            break
    if principled is None:
        principled = nodes.new(type='ShaderNodeBsdfPrincipled')
        principled.location = (0, 0)

    output = None
    for n in nodes:
        if n.type == 'OUTPUT_MATERIAL':
            output = n
            break
    if output is None:
        output = nodes.new(type='ShaderNodeOutputMaterial')
        output.location = (300, 0)

    # Ensure principled connected to output surface
    try:
        surf_input = output.inputs.get('Surface')
        if surf_input and not surf_input.is_linked:
            bsdf_out = principled.outputs.get('BSDF')
            if bsdf_out:
                links.new(bsdf_out, surf_input)
    except Exception:
        pass

    return mat, principled, output


def setup_normal_map_nodes(mat, image, principled):
    """Connect image -> Normal Map -> Principled BSDF Normal input."""
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links

    tex_node = None
    for n in nodes:
        if n.type == 'TEX_IMAGE' and getattr(n, "image", None) == image:
            tex_node = n
            break
    if tex_node is None:
        tex_node = nodes.new(type='ShaderNodeTexImage')
        tex_node.location = (-600, -300)
    tex_node.image = image
    try:
        tex_node.interpolation = 'Linear'
    except Exception:
        pass

    # Set image color space to Non-Color if possible
    try:
        if image.colorspace_settings and hasattr(image.colorspace_settings, "name"):
            try:
                image.colorspace_settings.name = 'Non-Color'
            except Exception:
                pass
    except Exception:
        pass

    normal_node = None
    for n in nodes:
        if n.type == 'NORMAL_MAP':
            normal_node = n
            break
    if normal_node is None:
        normal_node = nodes.new(type='ShaderNodeNormalMap')
        normal_node.location = (-300, -300)
    try:
        normal_node.space = 'TANGENT'
    except Exception:
        pass

    # Link image color -> normal map color
    try:
        color_out = tex_node.outputs.get('Color')
        color_in = normal_node.inputs.get('Color')
        if color_out and color_in:
            for l in list(color_in.links):
                links.remove(l)
            links.new(color_out, color_in)
    except Exception as e:
        log_warn(f"Could not link image to normal map: {e}")

    # Link normal map -> principled normal
    try:
        norm_out = normal_node.outputs.get('Normal')
        norm_in = principled.inputs.get('Normal')
        if norm_out and norm_in:
            for l in list(norm_in.links):
                links.remove(l)
            links.new(norm_out, norm_in)
    except Exception as e:
        log_warn(f"Could not link normal map to principled: {e}")

    return tex_node, normal_node


def get_or_create_pin_group(obj, name="PIN_PROTECT"):
    vg = obj.vertex_groups.get(name)
    if vg is None:
        vg = obj.vertex_groups.new(name=name)
    return vg


def decimate_object(context, obj, max_tris, protect_uv_seams_sharp, use_pin_group):
    """Apply a collapse decimate modifier to reach max_tris. Returns (before, after, applied)."""
    before = count_tris(obj, depsgraph=None)
    if before <= max_tris or before == 0:
        return before, before, False

    ratio = max_tris / float(before)
    ratio = max(0.0, min(1.0, ratio))

    mod = obj.modifiers.new(name="PF_DECIMATE", type='DECIMATE')
    mod.decimate_type = 'COLLAPSE'
    mod.ratio = ratio
    try:
        mod.use_collapse_triangulate = True
    except Exception:
        pass

    if protect_uv_seams_sharp:
        try:
            mod.delimit = {'UV', 'SEAM', 'SHARP'}
        except Exception:
            try:
                mod.delimit = {'SEAM', 'SHARP'}
            except Exception:
                pass

    if use_pin_group and "PIN_PROTECT" in obj.vertex_groups:
        mod.vertex_group = "PIN_PROTECT"
        try:
            mod.invert_vertex_group = True
        except Exception:
            pass

    # Apply modifier
    select_only(context, [obj])
    context.view_layer.objects.active = obj
    try:
        bpy.ops.object.modifier_apply(modifier=mod.name)
    except Exception as e:
        log_warn(f"Modifier apply failed for {obj.name}: {e}")
        try:
            obj.modifiers.remove(mod)
        except Exception:
            pass
        return before, count_tris(obj, depsgraph=None), False

    after = count_tris(obj, depsgraph=None)
    return before, after, True


def bake_normal_map(context, high_obj, low_obj, output_dir, resolution, obj_name):
    """
    Bake tangent-space normal map from high_obj to low_obj using Cycles.
    Returns saved image filepath or None.
    """
    if not ensure_uv_map(low_obj):
        log_warn(f"Skipping bake for {obj_name}: no UV map.")
        return None

    mat, principled, _output = get_or_create_principled_material(low_obj)

    # Create bake image
    img_name = f"{obj_name}_Normal"
    image = bpy.data.images.get(img_name)
    if image is None:
        image = bpy.data.images.new(name=img_name, width=resolution, height=resolution, alpha=False, float_buffer=False)
    else:
        try:
            image.scale(resolution, resolution)
        except Exception:
            pass
    try:
        image.generated_color = (0.5, 0.5, 1.0, 1.0)
    except Exception:
        pass

    # Ensure image node exists and is active for bake
    tex_node, _normal_node = setup_normal_map_nodes(mat, image, principled)

    # Make the image node active and selected for bake
    nodes = mat.node_tree.nodes
    for n in nodes:
        try:
            n.select = False
        except Exception:
            pass
    tex_node.select = True
    nodes.active = tex_node

    # Save render settings
    scene = context.scene
    prev_engine = scene.render.engine
    prev_samples = None
    prev_margin = None
    prev_use_selected = None
    prev_use_clear = None

    try:
        scene.render.engine = 'CYCLES'
    except Exception as e:
        log_warn(f"Cannot switch to CYCLES for baking: {e}")
        return None

    try:
        if hasattr(scene, "cycles"):
            prev_samples = scene.cycles.samples
            scene.cycles.samples = 1
    except Exception:
        pass
    try:
        prev_margin = scene.render.bake.margin
        scene.render.bake.margin = 16
        prev_use_selected = scene.render.bake.use_selected_to_active
        prev_use_clear = scene.render.bake.use_clear
        scene.render.bake.use_selected_to_active = True
        scene.render.bake.use_clear = True
        try:
            scene.render.bake.max_ray_distance = 0.1
        except Exception:
            pass
        try:
            scene.render.bake.cage_extrusion = 0.05
        except Exception:
            pass
    except Exception:
        pass

    # Select high then low (active)
    select_only(context, [high_obj, low_obj])
    context.view_layer.objects.active = low_obj

    baked = False
    try:
        bpy.ops.object.bake(type='NORMAL', use_selected_to_active=True, normal_space='TANGENT', use_clear=True, margin=16)
        baked = True
    except TypeError:
        try:
            bpy.ops.object.bake(type='NORMAL')
            baked = True
        except Exception as e:
            log_warn(f"Bake failed for {obj_name}: {e}")
    except Exception as e:
        log_warn(f"Bake failed for {obj_name}: {e}")

    # Restore settings
    try:
        scene.render.engine = prev_engine
    except Exception:
        pass
    try:
        if prev_samples is not None and hasattr(scene, "cycles"):
            scene.cycles.samples = prev_samples
    except Exception:
        pass
    try:
        if prev_margin is not None:
            scene.render.bake.margin = prev_margin
        if prev_use_selected is not None:
            scene.render.bake.use_selected_to_active = prev_use_selected
        if prev_use_clear is not None:
            scene.render.bake.use_clear = prev_use_clear
    except Exception:
        pass

    if not baked:
        return None

    # Save image
    img_path = os.path.join(output_dir, f"{img_name}.png")
    try:
        image.filepath_raw = img_path
        image.file_format = 'PNG'
        image.save()
        log_info(f"Saved normal map: {img_path}")
        return img_path
    except Exception as e:
        log_warn(f"Could not save baked normal map for {obj_name}: {e}")
        return None


def duplicate_object(context, obj, name_suffix="_HIGH"):
    """Duplicate a single object with its data."""
    new_obj = obj.copy()
    if obj.data:
        try:
            new_obj.data = obj.data.copy()
        except Exception:
            pass
    new_obj.name = obj.name + name_suffix
    # Link to same collection as original
    coll = obj.users_collection[0] if obj.users_collection else context.scene.collection
    coll.objects.link(new_obj)
    # Copy transforms
    try:
        new_obj.location = obj.location.copy()
        new_obj.rotation_euler = obj.rotation_euler.copy()
        new_obj.scale = obj.scale.copy()
    except Exception:
        pass
    return new_obj


def safe_remove_object(obj):
    try:
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data and hasattr(data, "users") and data.users == 0:
            try:
                if isinstance(data, bpy.types.Mesh):
                    bpy.data.meshes.remove(data)
            except Exception:
                pass
    except Exception as e:
        log_warn(f"Could not remove temporary object: {e}")


def gather_export_objects(context, target_meshes):
    """Return meshes plus their parent armatures (unique)."""
    objs = []
    seen = set()
    for o in target_meshes:
        if o.name not in seen:
            objs.append(o)
            seen.add(o.name)
        arm = get_parent_armature(o)
        if arm and arm.name not in seen:
            objs.append(arm)
            seen.add(arm.name)
    return objs


def export_glb(context, filepath, export_objects):
    select_only(context, export_objects)
    try:
        bpy.ops.export_scene.gltf(
            filepath=filepath,
            export_format='GLB',
            use_selection=True,
            export_apply=True,
            export_texcoords=True,
            export_normals=True,
            export_materials='EXPORT',
            export_animations=True,
            export_skins=True,
            export_yup=True,
        )
        return True, None
    except Exception:
        try:
            bpy.ops.export_scene.gltf(filepath=filepath, export_format='GLB', use_selection=True)
            return True, None
        except Exception as e2:
            return False, str(e2)


def export_gltf_separate(context, filepath, export_objects):
    select_only(context, export_objects)
    try:
        bpy.ops.export_scene.gltf(
            filepath=filepath,
            export_format='GLTF_SEPARATE',
            use_selection=True,
            export_apply=True,
            export_texcoords=True,
            export_normals=True,
            export_materials='EXPORT',
            export_animations=True,
            export_skins=True,
            export_yup=True,
        )
        return True, None
    except Exception:
        try:
            bpy.ops.export_scene.gltf(filepath=filepath, export_format='GLTF_SEPARATE', use_selection=True)
            return True, None
        except Exception as e2:
            return False, str(e2)


def export_fbx(context, filepath, export_objects):
    select_only(context, export_objects)
    try:
        bpy.ops.export_scene.fbx(
            filepath=filepath,
            use_selection=True,
            add_leaf_bones=False,
            path_mode='COPY',
            embed_textures=False,
            apply_scale_options='FBX_SCALE_NONE',
            bake_anim=True,
            use_mesh_modifiers=True,
            mesh_smooth_type='FACE',
            axis_forward='-Z',
            axis_up='Y',
        )
        return True, None
    except Exception:
        try:
            bpy.ops.export_scene.fbx(filepath=filepath, use_selection=True, add_leaf_bones=False, path_mode='COPY')
            return True, None
        except Exception as e2:
            return False, str(e2)


def export_obj(context, filepath, export_objects):
    select_only(context, export_objects)
    # Blender 4+ / 5.x uses wm.obj_export
    if hasattr(bpy.ops.wm, "obj_export"):
        try:
            bpy.ops.wm.obj_export(
                filepath=filepath,
                export_selected_objects=True,
                export_uv=True,
                export_normals=True,
                export_materials=True,
                export_triangulated_mesh=False,
                export_object_groups=True,
                export_material_groups=False,
                path_mode='AUTO',
            )
            return True, None
        except Exception:
            try:
                bpy.ops.wm.obj_export(filepath=filepath, export_selected_objects=True)
                return True, None
            except Exception as e2:
                return False, str(e2)
    # Legacy fallback
    if hasattr(bpy.ops.export_scene, "obj"):
        try:
            bpy.ops.export_scene.obj(filepath=filepath, use_selection=True, use_materials=True)
            return True, None
        except Exception as e2:
            return False, str(e2)
    return False, "OBJ exporter not available"


def export_dae(context, filepath, export_objects):
    select_only(context, export_objects)
    # Try wm.collada_export (common) then export_scene.dae
    if hasattr(bpy.ops.wm, "collada_export"):
        try:
            bpy.ops.wm.collada_export(filepath=filepath, selected=True, apply_modifiers=True)
            return True, None
        except Exception:
            try:
                bpy.ops.wm.collada_export(filepath=filepath)
                return True, None
            except Exception as e2:
                return False, str(e2)
    if hasattr(bpy.ops.export_scene, "dae"):
        try:
            bpy.ops.export_scene.dae(filepath=filepath, use_selection=True)
            return True, None
        except Exception as e2:
            return False, str(e2)
    return False, "Collada exporter not available"


def export_blend_copy(context, filepath):
    try:
        bpy.ops.wm.save_as_mainfile(filepath=filepath, copy=True)
        return True, None
    except Exception as e:
        return False, str(e)


# ---------------------------------------------------------------------------
# Property Group
# ---------------------------------------------------------------------------

class POLYFORGE_PG_Properties(PropertyGroup):
    # Panel 1: Mesh Clean Up & Rigging Protection
    apply_transforms: BoolProperty(
        name="Apply All Transforms",
        description="Apply Location, Rotation, and Scale (recommended for 1:1 scale in Godot)",
        default=True,
    )
    merge_and_clean: BoolProperty(
        name="Merge by Distance & Delete Loose",
        description="Merge duplicate vertices by distance and delete loose geometry",
        default=True,
    )
    merge_threshold: FloatProperty(
        name="Merge Threshold",
        description="Distance threshold for merging vertices",
        default=0.0001,
        min=0.0,
        soft_max=0.01,
        precision=6,
    )
    clean_vertex_groups: BoolProperty(
        name="Clean Vertex Groups (Keep Mixamo & PIN_)",
        description="Remove empty/unused vertex groups but keep groups starting with 'mixamorig:' or 'PIN_'",
        default=True,
    )

    # Panel 2: Smart Decimation & Auto-Bake
    enable_decimate: BoolProperty(
        name="Enable Smart Decimate",
        description="Decimate meshes that exceed the triangle target",
        default=True,
    )
    max_tris: IntProperty(
        name="Max Triangles Target",
        description="Target maximum triangle count per mesh object",
        default=5000,
        min=0,
        soft_max=200000,
    )
    protect_uv_seams_sharp: BoolProperty(
        name="Protect UV Seams & Sharp Edges",
        description="Preserve UV boundaries, seams, and sharp edges during decimation",
        default=True,
    )
    skip_prefix: StringProperty(
        name="Skip Prefix (Whitelist)",
        description="Comma-separated prefixes. Objects starting with any of these will not be decimated",
        default="HERO_, CHAR_, NO_DECIMATE_",
    )
    auto_bake_normal: BoolProperty(
        name="Auto-Bake Normal Map",
        description="Bake a tangent-space normal map from high-poly to decimated low-poly using Cycles",
        default=False,
    )
    bake_resolution: EnumProperty(
        name="Bake Resolution",
        description="Resolution of the baked normal map",
        items=[
            ('512', "512", "512 x 512"),
            ('1024', "1024", "1024 x 1024"),
            ('2048', "2048", "2048 x 2048"),
        ],
        default='1024',
    )

    # Panel 3: Multi-Format Batch Exporter
    output_dir: StringProperty(
        name="Output Directory",
        description="Export directory. Supports Blender-relative '//' paths and Godot-style 'res://'",
        default="//exports/",
        subtype='DIR_PATH',
    )
    export_scope: EnumProperty(
        name="Scope",
        description="Which mesh objects to process/export",
        items=[
            ('SELECTED', "Selected Objects Only", "Process/export only selected mesh objects"),
            ('VISIBLE', "All Visible Mesh Objects", "Process/export all visible mesh objects in the view layer"),
        ],
        default='SELECTED',
    )
    export_glb: BoolProperty(
        name=".glb (Binary glTF)",
        description="Export as binary glTF (recommended for Godot 4)",
        default=True,
    )
    export_gltf: BoolProperty(
        name=".gltf (Separate + Textures)",
        description="Export as glTF Separate with external textures",
        default=False,
    )
    export_fbx: BoolProperty(
        name=".fbx",
        description="Export as FBX (add_leaf_bones=False, path_mode='COPY')",
        default=False,
    )
    export_obj: BoolProperty(
        name=".obj (+ .mtl)",
        description="Export as OBJ using Blender 5.x wm.obj_export",
        default=False,
    )
    export_dae: BoolProperty(
        name=".dae (Collada)",
        description="Export as Collada (.dae)",
        default=False,
    )
    export_blend: BoolProperty(
        name=".blend (Clean Copy)",
        description="Save a clean copy of the current .blend file to the output directory",
        default=False,
    )

    # Panel 4: Stats
    last_before_tris: IntProperty(
        name="Before Tris",
        default=0,
    )
    last_after_tris: IntProperty(
        name="After Tris",
        default=0,
    )
    last_reduction: FloatProperty(
        name="Reduction %",
        default=0.0,
        precision=2,
    )
    last_files: StringProperty(
        name="Last Exported Files",
        default="",
    )
    last_status: StringProperty(
        name="Last Status",
        default="Ready.",
    )


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------

class POLYFORGE_OT_MarkPinProtect(Operator):
    """Assign selected vertices (Edit Mode) to the PIN_PROTECT vertex group"""
    bl_idname = "polyforge.mark_pin_protect"
    bl_label = "Tandai Area Terpilih sebagai PIN_PROTECT"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and context.mode == 'EDIT_MESH'

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "No active mesh object.")
            return {'CANCELLED'}

        # Ensure we are in edit mode
        if context.mode != 'EDIT_MESH':
            self.report({'ERROR'}, "Switch to Edit Mode and select vertices first.")
            return {'CANCELLED'}

        # Check selection
        try:
            bm = bmesh.from_edit_mesh(obj.data)
            bm.verts.ensure_lookup_table()
            selected_verts = [v.index for v in bm.verts if v.select]
        except Exception as e:
            self.report({'ERROR'}, f"Could not read selected vertices: {e}")
            return {'CANCELLED'}

        if not selected_verts:
            self.report({'WARNING'}, "No vertices selected. Select vertices in Edit Mode first.")
            return {'CANCELLED'}

        # Switch to object mode to assign weights reliably
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception as e:
            self.report({'ERROR'}, f"Could not switch to Object Mode: {e}")
            return {'CANCELLED'}

        vg = get_or_create_pin_group(obj, "PIN_PROTECT")
        try:
            vg.add(selected_verts, 1.0, 'REPLACE')
        except Exception as e:
            self.report({'ERROR'}, f"Failed to assign vertices to PIN_PROTECT: {e}")
            try:
                bpy.ops.object.mode_set(mode='EDIT')
            except Exception:
                pass
            return {'CANCELLED'}

        # Return to edit mode
        try:
            bpy.ops.object.mode_set(mode='EDIT')
        except Exception:
            pass

        self.report({'INFO'}, f"Assigned {len(selected_verts)} vertices to 'PIN_PROTECT' on '{obj.name}'.")
        return {'FINISHED'}


class POLYFORGE_OT_ForgeExport(Operator):
    """Clean, decimate, bake (optional), and export selected/visible mesh assets"""
    bl_idname = "polyforge.forge_export"
    bl_label = "FORGE & EXPORT ASSETS"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        props = context.scene.polyforge_props
        ensure_object_mode(context)

        targets = get_target_meshes(context, props)
        if not targets:
            props.last_status = "No target mesh objects found."
            self.report({'ERROR'}, "No target mesh objects found. Select meshes or choose 'All Visible Mesh Objects'.")
            return {'CANCELLED'}

        # Resolve and create output directory
        out_dir = resolve_output_dir(props.output_dir)
        try:
            ensure_dir(out_dir)
        except Exception as e:
            props.last_status = f"Output directory error: {e}"
            self.report({'ERROR'}, f"Could not create output directory: {out_dir} ({e})")
            return {'CANCELLED'}

        # Save selection/active to restore later
        prev_active = context.view_layer.objects.active
        prev_selected = [o for o in context.selected_objects]

        # Stats before
        before_tris = total_tris(targets, depsgraph=None)
        props.last_before_tris = before_tris
        props.last_after_tris = before_tris
        props.last_reduction = 0.0
        props.last_files = ""
        props.last_status = "Processing..."

        exported_files = []
        warnings = []

        try:
            # Process each target mesh
            for obj in list(targets):
                if obj is None or obj.type != 'MESH' or obj.name not in bpy.data.objects:
                    continue

                # 1) Apply transforms
                if props.apply_transforms:
                    try:
                        apply_all_transforms(context, obj)
                    except Exception as e:
                        warnings.append(f"{obj.name}: apply transforms failed ({e})")

                # 2) Clean up geometry
                if props.merge_and_clean:
                    try:
                        merge_by_distance_and_delete_loose(context, obj, props.merge_threshold)
                    except Exception as e:
                        warnings.append(f"{obj.name}: clean up failed ({e})")

                # 3) Clean vertex groups (keep mixamorig: and PIN_)
                if props.clean_vertex_groups:
                    try:
                        removed = clean_vertex_groups_keep_protected(obj)
                        if removed > 0:
                            log_info(f"Removed {removed} empty vertex groups from {obj.name}")
                    except Exception as e:
                        warnings.append(f"{obj.name}: vertex group cleanup failed ({e})")

                # 4) Smart decimation (+ optional bake)
                if props.enable_decimate:
                    try:
                        current_tris = count_tris(obj, depsgraph=None)
                        whitelisted = is_whitelisted(obj.name, props.skip_prefix)
                        if (not whitelisted) and current_tris > props.max_tris:
                            use_pin = "PIN_PROTECT" in obj.vertex_groups
                            if props.auto_bake_normal:
                                high_obj = None
                                try:
                                    high_obj = duplicate_object(context, obj, name_suffix="_PF_HIGH")
                                    # Decimate low poly
                                    decimate_object(
                                        context,
                                        obj,
                                        props.max_tris,
                                        props.protect_uv_seams_sharp,
                                        use_pin_group=use_pin,
                                    )
                                    # Bake normal map from high to low
                                    bake_path = bake_normal_map(
                                        context,
                                        high_obj,
                                        obj,
                                        out_dir,
                                        int(props.bake_resolution),
                                        obj.name,
                                    )
                                    if bake_path:
                                        exported_files.append(os.path.basename(bake_path))
                                    else:
                                        warnings.append(f"{obj.name}: normal bake skipped/failed")
                                except Exception as e:
                                    warnings.append(f"{obj.name}: bake/decimate failed ({e})")
                                finally:
                                    if high_obj is not None and high_obj.name in bpy.data.objects:
                                        safe_remove_object(high_obj)
                            else:
                                decimate_object(
                                    context,
                                    obj,
                                    props.max_tris,
                                    props.protect_uv_seams_sharp,
                                    use_pin_group=use_pin,
                                )
                        elif whitelisted:
                            log_info(f"Skipped decimation for whitelisted object: {obj.name}")
                    except Exception as e:
                        warnings.append(f"{obj.name}: decimation failed ({e})")

            # Refresh target list (objects still exist)
            targets = [o for o in targets if o is not None and o.name in bpy.data.objects and o.type == 'MESH']
            if not targets:
                props.last_status = "No valid mesh objects remained after processing."
                self.report({'ERROR'}, "No valid mesh objects remained after processing.")
                return {'CANCELLED'}

            # 5) Export
            export_objects = gather_export_objects(context, targets)
            # Ensure object mode before export
            ensure_object_mode(context)

            # Build base filename
            base_name = targets[0].name if len(targets) == 1 else bpy.path.display_name_from_filepath(bpy.data.filepath) or "PolyForge_Assets"
            if not base_name:
                base_name = "PolyForge_Assets"

            # Export selected formats
            if props.export_glb:
                fp = os.path.join(out_dir, base_name + ".glb")
                ok, err = export_glb(context, fp, export_objects)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"GLB export failed: {err}")

            if props.export_gltf:
                fp = os.path.join(out_dir, base_name + ".gltf")
                ok, err = export_gltf_separate(context, fp, export_objects)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"glTF export failed: {err}")

            if props.export_fbx:
                fp = os.path.join(out_dir, base_name + ".fbx")
                ok, err = export_fbx(context, fp, export_objects)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"FBX export failed: {err}")

            if props.export_obj:
                fp = os.path.join(out_dir, base_name + ".obj")
                ok, err = export_obj(context, fp, export_objects)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"OBJ export failed: {err}")

            if props.export_dae:
                fp = os.path.join(out_dir, base_name + ".dae")
                ok, err = export_dae(context, fp, export_objects)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"DAE export failed: {err}")

            if props.export_blend:
                fp = os.path.join(out_dir, base_name + "_clean.blend")
                ok, err = export_blend_copy(context, fp)
                if ok:
                    exported_files.append(os.path.basename(fp))
                else:
                    warnings.append(f"BLEND copy failed: {err}")

            # 6) Stats after
            after_tris = total_tris(targets, depsgraph=None)
            props.last_before_tris = before_tris
            props.last_after_tris = after_tris
            if before_tris > 0:
                reduction = ((before_tris - after_tris) / float(before_tris)) * 100.0
            else:
                reduction = 0.0
            props.last_reduction = round(reduction, 2)

            # Unique file list (preserve order)
            seen = set()
            uniq_files = []
            for f in exported_files:
                if f not in seen:
                    seen.add(f)
                    uniq_files.append(f)
            props.last_files = ", ".join(uniq_files) if uniq_files else "(no files exported)"

            status_parts = [f"Done. Tris {before_tris} -> {after_tris} ({props.last_reduction:.2f}% reduction)."]
            if warnings:
                status_parts.append(f"{len(warnings)} warning(s).")
            props.last_status = " ".join(status_parts)

            # Restore selection
            try:
                select_only(context, [o for o in prev_selected if o and o.name in bpy.data.objects])
                if prev_active and prev_active.name in bpy.data.objects:
                    context.view_layer.objects.active = prev_active
            except Exception:
                pass

            # Report
            msg = f"PolyForge: {before_tris} -> {after_tris} tris ({props.last_reduction:.2f}%). Saved to: {out_dir}"
            if warnings:
                msg += f" | Warnings: {len(warnings)} (see console)"
                for w in warnings:
                    log_warn(w)
            self.report({'INFO'}, msg)
            log_info(msg)
            if uniq_files:
                log_info("Exported files: " + ", ".join(uniq_files))

            return {'FINISHED'}

        except Exception as e:
            tb = traceback.format_exc()
            log_err(tb)
            props.last_status = f"Error: {e}"
            self.report({'ERROR'}, f"PolyForge failed: {e}")
            # Try to restore mode/selection
            try:
                ensure_object_mode(context)
            except Exception:
                pass
            return {'CANCELLED'}


# ---------------------------------------------------------------------------
# UI Panel
# ---------------------------------------------------------------------------

class POLYFORGE_PT_MainPanel(Panel):
    bl_label = "PolyForge"
    bl_idname = "POLYFORGE_PT_main_panel"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "PolyForge"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        props = scene.polyforge_props

        # Panel 1: Mesh Clean Up & Rigging Protection
        box = layout.box()
        box.label(text="1. Mesh Clean Up & Rigging Protection", icon='BRUSH_DATA')
        col = box.column(align=True)
        col.prop(props, "apply_transforms")
        col.prop(props, "merge_and_clean")
        row = col.row(align=True)
        row.enabled = props.merge_and_clean
        row.prop(props, "merge_threshold")
        col.prop(props, "clean_vertex_groups")
        box.separator()
        box.operator("polyforge.mark_pin_protect", icon='PINNED')

        # Panel 2: Smart Decimation & Auto-Bake
        box = layout.box()
        box.label(text="2. Smart Decimation & Auto-Bake", icon='MOD_DECIM')
        col = box.column(align=True)
        col.prop(props, "enable_decimate")
        sub = col.column(align=True)
        sub.enabled = props.enable_decimate
        sub.prop(props, "max_tris")
        sub.prop(props, "protect_uv_seams_sharp")
        sub.prop(props, "skip_prefix")
        box.separator()
        col2 = box.column(align=True)
        col2.enabled = props.enable_decimate
        col2.prop(props, "auto_bake_normal")
        row = col2.row(align=True)
        row.enabled = props.enable_decimate and props.auto_bake_normal
        row.prop(props, "bake_resolution", text="Resolution")

        # Panel 3: Multi-Format Batch Exporter
        box = layout.box()
        box.label(text="3. Multi-Format Batch Exporter", icon='EXPORT')
        col = box.column(align=True)
        col.prop(props, "output_dir")
        col.prop(props, "export_scope", text="Scope")
        box.separator()
        col = box.column(align=True)
        col.label(text="Export Formats:")
        col.prop(props, "export_glb")
        col.prop(props, "export_gltf")
        col.prop(props, "export_fbx")
        col.prop(props, "export_obj")
        col.prop(props, "export_dae")
        col.prop(props, "export_blend")

        # Panel 4: Eksekusi & Statistik Real-Time
        box = layout.box()
        box.label(text="4. Eksekusi & Statistik", icon='PLAY')
        row = box.row(align=True)
        row.scale_y = 1.6
        row.operator("polyforge.forge_export", icon='SHADERFX')

        box.separator()
        stat = box.box()
        stat.label(text="Status Statistik", icon='INFO')
        stat.label(text=f"Sebelum: {props.last_before_tris} tris")
        stat.label(text=f"Sesudah: {props.last_after_tris} tris")
        stat.label(text=f"Reduksi: {props.last_reduction:.2f}%")
        stat.label(text="Status:")
        # Wrap status/files in a compact way
        stat.label(text=props.last_status[:120] if props.last_status else "Ready.")
        stat.label(text="File diekspor:")
        files_text = props.last_files if props.last_files else "-"
        # Show files in chunks to avoid overly long single line
        max_len = 70
        if len(files_text) <= max_len:
            stat.label(text=files_text)
        else:
            # Split by comma for readability
            parts = [p.strip() for p in files_text.split(",") if p.strip()]
            line = ""
            for p in parts:
                candidate = (line + ", " + p).strip(", ") if line else p
                if len(candidate) > max_len and line:
                    stat.label(text=line + ",")
                    line = p
                else:
                    line = candidate
            if line:
                stat.label(text=line)

        # Small hint
        box.separator()
        hint = box.column(align=True)
        hint.scale_y = 0.8
        hint.label(text="Tip: Gunakan PIN_PROTECT untuk area penting", icon='LIGHT')


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

classes = (
    POLYFORGE_PG_Properties,
    POLYFORGE_OT_MarkPinProtect,
    POLYFORGE_OT_ForgeExport,
    POLYFORGE_PT_MainPanel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.polyforge_props = PointerProperty(type=POLYFORGE_PG_Properties)
    log_info("PolyForge registered.")


def unregister():
    try:
        del bpy.types.Scene.polyforge_props
    except Exception:
        pass
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass
    log_info("PolyForge unregistered.")


if __name__ == "__main__":
    register()
