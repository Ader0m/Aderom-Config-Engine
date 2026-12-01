# -*- coding: utf-8 -*-
import json
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from dataclasses import replace
from pathlib import Path

from tests.support import SRC  # noqa: F401

from core.resolver.assembly import AssemblyService
from core.composition import CoreComposition
from core.tools.cache import FileCacheSystem
from core.tree.graph import DisabledCache, ReferenceGraphBuilder
from core.tools.cache import ResolvedCache
from core.resolver.service import ResolverService
from core.tree.builder import TreeBuilder
from core.tree.query import TreeQueryService
from core.xml.service import XmlResolveService
from app.projects import ProjectError, ProjectService


class ProjectServiceTest(unittest.TestCase):
    def test_lifecycle_is_serialized(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            started = threading.Event()
            release = threading.Event()
            entered = []
            errors = []
            original = service.repository.write_meta

            def blocking_meta(project):
                entered.append(project.name)
                if len(entered) == 1:
                    started.set()
                    release.wait(2)
                return original(project)

            service.repository.write_meta = blocking_meta

            def make(name):
                try:
                    service.create(name)
                except Exception as exc:
                    errors.append(exc)

            first = threading.Thread(target=make, args=("first",))
            second = threading.Thread(target=make, args=("second",))
            first.start()
            self.assertTrue(started.wait(2))
            second.start()
            time.sleep(0.05)
            self.assertEqual(entered, ["first"])

            release.set()
            first.join(2)
            second.join(2)
            self.assertEqual(errors, [])
            self.assertEqual(entered, ["first", "second"])

    def test_invalid_project_dir_keeps_active_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("keep")

            bad = Path(d) / "bad"
            bad.mkdir()
            (bad / "file.txt").write_text("x", encoding="utf-8")

            with self.assertRaises(ProjectError):
                service.create("new", project_dir=str(bad))

            self.assertEqual(service.active.name, "keep")

    def test_load_is_serialized(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            first = service.create("first")
            second = service.create("second")
            entered = []
            errors = []
            started = threading.Event()
            release = threading.Event()
            original = service.repository.read_meta

            def blocking_meta(root):
                entered.append(Path(root).name)
                if len(entered) == 1:
                    started.set()
                    release.wait(2)
                return original(root)

            service.repository.read_meta = blocking_meta

            def load(project_id):
                try:
                    service.load(project_id)
                except Exception as exc:
                    errors.append(exc)

            thread1 = threading.Thread(target=load, args=(first.id,))
            thread2 = threading.Thread(target=load, args=(second.id,))
            thread1.start()
            self.assertTrue(started.wait(2))
            thread2.start()
            time.sleep(0.05)
            self.assertEqual(entered, [first.id])

            release.set()
            thread1.join(2)
            thread2.join(2)
            self.assertEqual(errors, [])
            self.assertEqual(entered, [first.id, second.id])

    def test_list_projects_is_serialized_with_create(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("first")
            started = threading.Event()
            release = threading.Event()
            writes = []
            errors = []
            original_read = service.repository.read_meta
            original_write = service.repository.write_meta

            def blocking_read(root):
                if not started.is_set():
                    started.set()
                    release.wait(2)
                return original_read(root)

            def tracked_write(project):
                writes.append(project.name)
                return original_write(project)

            service.repository.read_meta = blocking_read
            service.repository.write_meta = tracked_write

            def list_projects():
                try:
                    service.list_projects()
                except Exception as exc:
                    errors.append(exc)

            def create_project():
                try:
                    service.create("second")
                except Exception as exc:
                    errors.append(exc)

            listing = threading.Thread(target=list_projects)
            creating = threading.Thread(target=create_project)
            listing.start()
            self.assertTrue(started.wait(2))
            creating.start()
            time.sleep(0.05)
            self.assertEqual(writes, [])

            release.set()
            listing.join(2)
            creating.join(2)

            self.assertEqual(errors, [])
            self.assertEqual(writes, ["second"])

    def test_list_projects_honors_should_stop(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("project")

            self.assertEqual(
                service.list_projects(should_stop=lambda: True),
                [],
            )

    def test_failed_project_dir_creation_keeps_previous_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            old = service.create("keep")

            with patch(
                "pathlib.Path.mkdir",
                side_effect=OSError("access denied"),
            ):
                with self.assertRaisesRegex(
                    ProjectError,
                    "Не удалось создать каталог проекта",
                ):
                    service.create("new")

            self.assertEqual(service.active.id, old.id)

    def test_close_is_serialized(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("active")
            entered = []
            started = threading.Event()
            release = threading.Event()
            original = service.flush

            def blocking_flush():
                entered.append(True)
                if len(entered) == 1:
                    started.set()
                    release.wait(2)
                return original()

            service.flush = blocking_flush
            thread1 = threading.Thread(target=service.close)
            thread2 = threading.Thread(target=service.close)
            thread1.start()
            self.assertTrue(started.wait(2))
            thread2.start()
            time.sleep(0.05)
            self.assertEqual(len(entered), 1)

            release.set()
            thread1.join(2)
            thread2.join(2)
            self.assertEqual(len(entered), 1)
            self.assertIsNone(service.active)

    def test_delete_is_serialized(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("active")
            entered = []
            errors = []
            started = threading.Event()
            release = threading.Event()

            def blocking_rmtree(path):
                entered.append(Path(path).name)
                if len(entered) == 1:
                    started.set()
                    release.wait(2)
                return original(path)

            original = shutil.rmtree
            with patch(
                "app.projects.service.shutil.rmtree",
                side_effect=blocking_rmtree,
            ):
                def delete():
                    try:
                        service.delete_active_project()
                    except Exception as exc:
                        errors.append(exc)

                thread1 = threading.Thread(target=delete)
                thread2 = threading.Thread(target=delete)
                thread1.start()
                self.assertTrue(started.wait(2))
                thread2.start()
                time.sleep(0.05)
                self.assertEqual(len(entered), 1)

                release.set()
                thread1.join(2)
                thread2.join(2)

            self.assertEqual(len(entered), 1)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], ProjectError)
            self.assertIsNone(service.active)

    def test_delete_waits_for_write_lock(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("active")
            entered = []
            original = shutil.rmtree

            def recording_rmtree(path):
                entered.append(Path(path).name)
                return original(path)

            with patch(
                "app.projects.service.shutil.rmtree",
                side_effect=recording_rmtree,
            ):
                service._write_lock.acquire()
                try:
                    thread = threading.Thread(
                        target=service.delete_active_project,
                    )
                    thread.start()
                    time.sleep(0.05)
                    self.assertEqual(entered, [])
                finally:
                    service._write_lock.release()

                thread.join(2)
                self.assertFalse(thread.is_alive())

            self.assertEqual(len(entered), 1)
            self.assertIsNone(service.active)

    def test_failed_meta_write_keeps_active_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            old = service.create("old")

            def fail_meta(_project):
                raise OSError("disk full")

            service.repository.write_meta = fail_meta
            with self.assertRaises(OSError):
                service.create("new")

            self.assertEqual(service.active.id, old.id)
            self.assertEqual(
                [path.name for path in (Path(d) / "projects").iterdir()],
                [old.root_dir.name],
            )

    def test_failed_create_rolls_back_new_root(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            service = ProjectService(base)
            old = service.create("old")
            custom_parent = Path(d) / "custom_parent"
            new_dir = custom_parent / "new_project"

            def fail_meta(_project):
                raise OSError("disk full")

            service.repository.write_meta = fail_meta
            with self.assertRaises(OSError):
                service.create("new", project_dir=str(new_dir))

            self.assertEqual(service.active.id, old.id)
            self.assertFalse(new_dir.exists())
            self.assertNotIn(
                custom_parent.resolve(),
                service._project_roots,
            )
            roots = json.loads(
                (base / service.ROOTS_NAME).read_text(encoding="utf-8")
            )
            self.assertNotIn(str(custom_parent.resolve()), roots)

    def test_activation_failure_restores_previous_project(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            service = ProjectService(base)
            old = service.create("old")
            original_activate = service.session.activate
            failed = [False]

            def activate(project):
                if project.name == "new" and not failed[0]:
                    failed[0] = True
                    raise RuntimeError("activate failed")
                return original_activate(project)

            service.session.activate = activate
            with self.assertRaises(RuntimeError):
                service.create("new")

            self.assertEqual(service.active.id, old.id)
            self.assertEqual(
                [path.name for path in base.iterdir()],
                [old.root_dir.name],
            )

    def test_list_projects_skips_incomplete_directories(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            service = ProjectService(base)
            valid = service.create("valid")

            broken = base / "broken"
            broken.mkdir()
            (broken / service.META_NAME).write_text(
                "{not json",
                encoding="utf-8",
            )
            (base / "empty").mkdir()

            projects = service.list_projects()

            self.assertEqual([project.id for project in projects], [valid.id])

    def _services(self, d, cfg, root):
        cache = FileCacheSystem()
        forest = TreeBuilder(cache).build(
            cfg,
            root,
            use_cache=False,
        )
        resolver = ResolverService(
            cache,
            ResolvedCache(cache_dir=Path(d) / "cache"),
        )
        resolver.ensure_adapter(forest, cfg)
        services = CoreComposition(
            tree_builder=TreeBuilder(cache),
            tree_query=TreeQueryService(),
            graph_builder=ReferenceGraphBuilder(DisabledCache()),
            resolver_service=resolver,
            assembly_service=AssemblyService(
                resolver,
                Path(d) / "generated",
            ),
            generated_dir=Path(d) / "generated",
            xml_resolve_service=XmlResolveService(),
        )
        return services, forest

    def test_create_save_close_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            service = ProjectService(base)
            project = service.create("Мой проект")

            self.assertTrue(service.is_active)
            self.assertEqual(project.name, "Мой проект")
            self.assertTrue((project.root_dir / "project.json").is_file())

            draft = service.update_draft(source, "[a]\nx = 2\n")
            self.assertTrue(draft.has_changes)
            self.assertTrue(draft.is_dirty)

            service.save_draft(source)
            self.assertFalse(draft.is_dirty)
            self.assertEqual(
                service.get_text(source),
                "[a]\nx = 2\n",
            )

            # Несохранённая правка должна уйти на диск при закрытии.
            service.update_draft(source, "[a]\nx = 3\n")
            self.assertTrue(service.get_draft(source).is_dirty)

            project_id = project.id
            service.close()
            self.assertFalse(service.is_active)

            loaded = service.load(project_id)
            self.assertEqual(loaded.name, "Мой проект")
            self.assertEqual(
                service.get_text(source),
                "[a]\nx = 3\n",
            )

    def test_project_overlay_is_cached_until_state_changes(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")
            service = ProjectService(Path(d) / "projects")
            service.create("Overlay")
            service.update_draft(source, "[a]\nx = 1\n")

            first = service.project_overlay()
            second = service.project_overlay()
            self.assertIs(first, second)
            self.assertEqual(first.source_files[source], "[a]\nx = 1\n")

            service.update_draft(source, "[a]\nx = 2\n")
            third = service.project_overlay()
            self.assertIsNot(first, third)
            self.assertEqual(third.source_files[source], "[a]\nx = 2\n")

    def test_autosave_event_does_not_carry_full_text(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            service = ProjectService(base)
            service.create("Events")
            service.update_draft(source, "[a]\nx = 2\n")
            saved = service.autosave()

            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0].kind, "file")
            self.assertFalse(hasattr(saved[0], "text"))
            self.assertGreater(saved[0].size, 0)

    def test_delete_active_project_removes_directory(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            service = ProjectService(base)
            project = service.create("Delete me")
            service.update_draft(source, "[a]\nx = 2\n")
            service.save_draft(source)

            root = project.root_dir
            self.assertTrue(root.is_dir())

            self.assertTrue(service.delete_active_project())
            self.assertFalse(service.is_active)
            self.assertFalse(root.exists())
            self.assertEqual(service.list_projects(), [])

    def test_delete_active_project_rejects_other_expected_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            first = service.create("first")
            second = service.create("second")

            with self.assertRaises(ProjectError):
                service.delete_active_project(expected_project=first)

            self.assertIs(service.active, second)
            self.assertTrue(second.root_dir.is_dir())

    def test_custom_project_directory_is_listed_and_deleted(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            external = Path(d) / "custom projects" / "my project"
            service = ProjectService(base)

            project = service.create(
                "My Project",
                save_mode="root",
                project_dir=external,
            )
            self.assertEqual(project.root_dir, external.resolve())
            self.assertTrue((external / "project.json").is_file())

            listed = service.list_projects()
            self.assertEqual(
                [item.root_dir for item in listed],
                [external.resolve()],
            )

            project_id = project.id
            service.close()

            # Внешний каталог запоминается в project_roots.json.
            reopened = ProjectService(base)
            listed = reopened.list_projects()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0].root_dir, external.resolve())
            loaded = reopened.load(project_id)
            self.assertEqual(loaded.root_dir, external.resolve())

            self.assertTrue(reopened.delete_active_project())
            self.assertFalse(external.exists())

    def test_patch_mode_can_be_changed_and_persisted(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            project = service.create("Mode")

            self.assertEqual(service.patch_mode(), "root")

            service.set_patch_mode("root")
            self.assertEqual(service.patch_mode(), "root")

            project_id = project.id
            service.close()
            service.load(project_id)

            self.assertEqual(service.patch_mode(), "root")

    def test_autosave_and_flush(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            source.write_text("[a]\nx = 1\n", encoding="windows-1251")

            service = ProjectService(base)
            service.create("Autosave")
            service.update_draft(source, "[a]\nx = 2\n")

            saved = service.autosave()
            self.assertEqual(len(saved), 1)
            self.assertFalse(service.get_draft(source).is_dirty)

            service.update_draft(source, "[a]\nx = 3\n")
            self.assertTrue(service.get_draft(source).is_dirty)
            service.flush()
            self.assertFalse(service.get_draft(source).is_dirty)

            service.update_resolved_draft(
                "resolved:tab",
                source,
                "RESOLVED: a.ltx",
                "[a]\nx = 3\n",
                "[a]\nx = 4\n",
            )
            saved = service.autosave()
            self.assertTrue(
                any(event.kind == "resolved" for event in saved)
            )
            self.assertFalse(
                service.get_resolved_draft("resolved:tab").is_dirty
            )

    def test_resolved_value_edit_keeps_line_sources_object(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            service = ProjectService(base)
            service.create("Sources")
            sources = (None, None, None)

            service.update_resolved_draft(
                "resolved:tab",
                source,
                "RESOLVED: a.ltx",
                "[a]\nx = 3\n",
                "[a]\nx = 3\n",
                line_sources=sources,
            )
            draft = service.get_resolved_draft("resolved:tab")
            self.assertIs(draft.line_sources, sources)

            service.update_resolved_draft(
                "resolved:tab",
                source,
                "RESOLVED: a.ltx",
                "[a]\nx = 3\n",
                "[a]\nx = 4\n",
                line_sources=sources,
            )

            self.assertIs(
                service.get_resolved_draft("resolved:tab").line_sources,
                sources,
            )

    def test_content_revision_tracks_changes_not_saves(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            service.create("Revision")
            source = Path(d) / "configs" / "a.ltx"

            before = service.content_revision
            service.update_draft(source, "[a]\nx = 1\n")
            changed = service.content_revision
            self.assertGreater(changed, before)

            service.save_draft(source)
            self.assertEqual(service.content_revision, changed)

            service.update_draft(source, "[a]\nx = 1\n")
            self.assertEqual(service.content_revision, changed)

            service.update_draft(source, "[a]\nx = 2\n")
            self.assertGreater(service.content_revision, changed)

    def test_requires_active_project(self):
        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            with self.assertRaises(ProjectError):
                service.update_draft(Path(d) / "a.ltx", "x")

    def test_resolved_draft_persists(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            root = Path(d) / "system.ltx"

            service = ProjectService(base)
            project = service.create("Resolved")
            service.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                "[a]\nx = 1\n",
                "[a]\nx = 2\n",
            )
            service.save_resolved_draft("resolved:system")

            project_id = project.id
            service.close()
            service.load(project_id)

            self.assertEqual(
                service.get_resolved_text("resolved:system"),
                "[a]\nx = 2\n",
            )
            self.assertEqual(len(service.changed_resolved_drafts()), 1)

    def test_build_preview_uses_real_patch_pipeline(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            project = ProjectService(Path(d) / "projects")
            project.create("Preview")
            project.update_draft(source, "[w]\ncost = 150\n")

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            self.assertEqual(preview.patch_count, 1)
            self.assertTrue(preview.items[0].ok)
            self.assertIn("cost = 150", preview.items[0].generated.text)
            # В режиме Root строка объединяет файлы корня: откат должен
            # знать черновик исходного файла.
            self.assertEqual(preview.items[0].kind, "root")
            self.assertIn(source, preview.items[0].rollback_paths)
            self.assertEqual(
                preview.revision_token,
                project.preview_revision_token(forest.cache_id),
            )
            project.update_draft(source, "[w]\ncost = 200\n")
            self.assertNotEqual(
                preview.revision_token,
                project.preview_revision_token(forest.cache_id),
            )

    def test_mod_file_edit_is_written_as_full_replacement(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            patch = cfg / "mod_a_custom.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")
            patch.write_text(
                "[w]\n; старый комментарий\ncost = 200\n",
                encoding="cp1251",
            )

            services, forest = self._services(d, cfg, root)
            project = ProjectService(Path(d) / "projects")
            project.create("Mod edit", save_mode="root")
            project.update_draft(
                patch,
                "[w]\n; новый комментарий\ncost = 300\n",
            )

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            item = preview.items[0]
            self.assertEqual(item.kind, "mod_file")
            self.assertTrue(item.ok, item.error)
            self.assertEqual(len(item.generated.files), 1)
            file = item.generated.files[0]
            self.assertEqual(
                file.relative_path,
                Path("gamedata") / "configs" / "mod_a_custom.ltx",
            )
            self.assertEqual(
                file.text,
                "[w]\n; новый комментарий\ncost = 300\n",
            )
            self.assertEqual(file.encoding, "windows-1251")
            self.assertIn(patch, item.rollback_paths)

            confirmed_risks = services.patch.patch_commit.risk_keys(item.plan)
            authorization = services.patch.patch_commit.authorize(
                item.generated,
                confirmed_risks=confirmed_risks,
            )
            written = services.patch.patch_commit.commit(
                item.generated,
                authorization,
                Path(d) / "patch_mod",
                expected_snapshot_id=item.generated.plan.snapshot_id,
                forbidden_roots=[cfg],
            ).paths
            self.assertEqual(len(written), 1)
            self.assertEqual(
                written[0],
                Path(d) / "patch_mod" / file.relative_path,
            )
            self.assertEqual(
                written[0].read_bytes().decode("windows-1251"),
                "[w]\n; новый комментарий\ncost = 300\n",
            )

    def test_root_preview_skips_per_item_resolver_checks(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            project = ProjectService(Path(d) / "projects")
            project.create("Preview")
            project.update_draft(source, "[w]\ncost = 150\n")

            verify_flags = []
            original_plan = services.patch.plan_ltx_patch

            def plan_ltx(*args, **kwargs):
                verify_flags.append(kwargs.get("verify_resolver", True))
                return original_plan(*args, **kwargs)

            services.patch.plan_ltx_patch = plan_ltx

            generated = []
            original_generate = services.patch.generate_patch

            def generate_patch(plan):
                generated.append(plan)
                return original_generate(plan)

            services.patch.generate_patch = generate_patch

            preview = project.build_preview(services.patch, forest)

            # В Root-режиме поштучный патч не проверяется резолвером:
            # остаётся ровно один проход на объединённый план.
            self.assertEqual(verify_flags, [False])
            self.assertEqual(len(generated), 1)
            self.assertTrue(preview.items[0].ok, preview.items[0].error)

            # В on_file поштучный патч — это и есть записываемый файл,
            # поэтому полная проверка обязана остаться.
            project.set_patch_mode("on_file")
            preview = project.build_preview(services.patch, forest)

            self.assertTrue(verify_flags[-1])
            self.assertTrue(preview.items[0].ok, preview.items[0].error)

    def test_build_preview_for_multiline_resolved_edit(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text(
                '[w]\ncost = 100\nname = "Old"\n',
                encoding="cp1251",
            )

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            baseline, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            edited = baseline.replace("cost = 100", "cost = 150")
            edited = edited.replace('name = "Old"', 'name = "New"')

            project = ProjectService(Path(d) / "projects")
            project.create("Multiline")
            project.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                baseline,
                edited,
                line_sources=sources,
            )

            preview = project.build_preview(services.patch, forest)
            item = preview.items[0]

            self.assertTrue(item.ok, item.error)
            self.assertIn("cost = 150", item.generated.text)
            self.assertIn('name = "New"', item.generated.text)

    def test_root_merges_files_of_one_root(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source_a = cfg / "a.ltx"
            source_b = cfg / "b.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n#include "b.ltx"\n',
                encoding="cp1251",
            )
            source_a.write_text("[a]\nx = 1\n", encoding="cp1251")
            source_b.write_text("[b]\ny = 1\n", encoding="cp1251")

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            project = ProjectService(Path(d) / "projects")
            project.create("Root", save_mode="root")
            project.update_draft(source_a, "[a]\nx = 2\n")
            project.update_draft(source_b, "[b]\ny = 2\n")

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            item = preview.items[0]
            self.assertEqual(item.kind, "root")
            self.assertTrue(item.ok, item.error)
            self.assertIn("x = 2", item.generated.text)
            self.assertIn("y = 2", item.generated.text)
            self.assertTrue(
                any("Файлов: 2" in note for note in item.notes)
            )

    def test_build_preview_for_section_rename(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            baseline, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            edited = baseline.replace("[w]", "[wr]")

            project = ProjectService(Path(d) / "projects")
            project.create("Rename")
            project.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                baseline,
                edited,
                line_sources=sources,
            )

            preview = project.build_preview(services.patch, forest)
            item = preview.items[0]

            self.assertTrue(item.ok, item.error)
            self.assertIn("@[wr]", item.generated.text)
            self.assertIn("!![w]", item.generated.text)

    def test_resolved_edit_overrides_existing_winner(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            existing_patch = cfg / "mod_system_old.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")
            existing_patch.write_text(
                "![w]\ncost = 200\n",
                encoding="cp1251",
            )

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            baseline, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            self.assertIn("cost = 200", baseline)
            edited = baseline.replace("cost = 200", "cost = 300")

            project = ProjectService(Path(d) / "projects")
            project.create("Override Winner")
            project.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                baseline,
                edited,
                line_sources=sources,
            )

            old_patch_before = existing_patch.read_bytes()

            preview = project.build_preview(services.patch, forest)
            item = preview.items[0]

            self.assertTrue(item.ok, item.error)
            self.assertIn("cost = 300", item.generated.text)
            self.assertEqual(
                item.generated.files[0].relative_path.name,
                "mod_system_~ace_override_winner.ltx",
            )
            self.assertTrue(item.generated.verification.ok)

            # round-trip: патч должен не только сгенерироваться, но и
            # победить существующий mod_system_old.ltx в Resolver4.
            patch_path = cfg / item.generated.files[0].relative_path.relative_to(
                Path("gamedata") / "configs"
            )
            patch_path.write_text(
                item.generated.text,
                encoding="windows-1251",
            )
            services.cache_control.invalidate_cache()
            resolved, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            self.assertIn("cost = 300", resolved)
            self.assertNotIn("cost = 200", resolved)
            cost_sources = [
                src
                for line, src in zip(resolved.splitlines(), sources)
                if line.strip() == "cost = 300"
            ]
            self.assertTrue(cost_sources)
            self.assertTrue(
                any(
                    src is not None
                    and "override_winner" in src.display
                    for src in cost_sources
                ),
                cost_sources,
            )
            self.assertEqual(existing_patch.read_bytes(), old_patch_before)

    def test_resolved_inherited_edit_inserts_into_winner_copy(self):
        from core.patching.ltx.document import parse_ltx_document

        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            addons = cfg / "weapon_addons.ltx"
            root.write_text(
                '#include "weapon_addons.ltx"\n',
                encoding="cp1251",
            )
            addons.write_text(
                "[addon]:booster\n"
                "remove_after_use = false\n"
                "cost = 0\n"
                "\n"
                "[0kp2]:addon\n"
                "inv_name = st_ace_nnnn_2_name\n"
                "\n"
                "[deltapoint]:addon\n"
                "inv_name = st_deltapoint\n",
                encoding="cp1251",
            )

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            baseline, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            edited = baseline.replace(
                "remove_after_use = false",
                "remove_after_use = true",
                1,
            )
            addons_before = addons.read_bytes()

            project = ProjectService(Path(d) / "projects")
            project.create("Inherited", save_mode="override")
            project.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                baseline,
                edited,
                line_sources=sources,
            )

            preview = project.build_preview(services.patch, forest)
            item = preview.items[0]

            self.assertTrue(item.ok, item.error)
            self.assertEqual(item.plan.format, "ltx_override")
            self.assertEqual(len(item.generated.files), 1)
            patch_file = item.generated.files[0]
            self.assertEqual(
                patch_file.relative_path,
                Path("gamedata") / "configs" / "weapon_addons.ltx",
            )
            patch_document = parse_ltx_document(patch_file.text)
            self.assertEqual(
                patch_document.values("0kp2").get(
                    "remove_after_use"
                ),
                "true",
            )
            self.assertEqual(
                patch_document.values("addon").get(
                    "remove_after_use"
                ),
                "false",
            )
            self.assertIsNone(
                patch_document.values("deltapoint").get(
                    "remove_after_use"
                )
            )
            self.assertTrue(
                any(
                    issue.code == "ltx_override_inherited_insert"
                    for issue in item.plan.warnings
                )
            )

            # До записи файл-победитель не изменяется.
            self.assertEqual(addons.read_bytes(), addons_before)

            # Полный круг: применить копию и заново собрать resolved.
            patch_path = cfg / patch_file.relative_path.relative_to(
                Path("gamedata") / "configs"
            )
            patch_path.write_text(
                patch_file.text,
                encoding=patch_file.encoding,
            )
            services.cache_control.invalidate_cache()
            resolved, _sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            document = parse_ltx_document(resolved)
            self.assertEqual(
                document.values("0kp2").get("remove_after_use"),
                "true",
            )
            self.assertEqual(
                document.values("addon").get("remove_after_use"),
                "false",
            )
            self.assertEqual(
                document.values("deltapoint").get(
                    "remove_after_use"
                ),
                "false",
            )

    def test_build_preview_for_resolved_draft(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source = cfg / "a.ltx"
            root.write_text('[system]\n#include "a.ltx"\n', encoding="cp1251")
            source.write_text("[w]\ncost = 100\n", encoding="cp1251")

            cache = FileCacheSystem()
            forest = TreeBuilder(cache).build(
                cfg,
                root,
                use_cache=False,
            )
            resolver = ResolverService(cache, ResolvedCache())
            resolver.ensure_adapter(forest, cfg)

            services = CoreComposition(
                tree_builder=TreeBuilder(cache),
                tree_query=TreeQueryService(),
                graph_builder=ReferenceGraphBuilder(DisabledCache()),
                resolver_service=resolver,
                assembly_service=AssemblyService(
                    resolver,
                    Path(d) / "generated",
                ),
                generated_dir=Path(d) / "generated",
                xml_resolve_service=XmlResolveService(),
            )

            baseline, sources = services.resolve.assemble_resolved(
                root,
                forest,
                cfg,
            )
            edited = baseline.replace("cost = 100", "cost = 150")
            self.assertNotEqual(baseline, edited)

            project = ProjectService(Path(d) / "projects")
            project.create("Resolved Preview", save_mode="on_file")
            project.update_resolved_draft(
                "resolved:system",
                root,
                "RESOLVED: system.ltx",
                baseline,
                edited,
                line_sources=sources,
            )

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            item = preview.items[0]
            self.assertEqual(item.kind, "resolved")
            self.assertTrue(item.ok, item.error)
            # On-file создаёт отдельный патч на изменённый документ, но
            # привязывает его к корню загрузки, а не к include-файлу.
            self.assertEqual(item.plan.target.root_path, root)
            self.assertIn("cost = 150", item.generated.text)


    def test_root_same_key_conflict_uses_later_path(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source_a = cfg / "a.ltx"
            source_b = cfg / "b.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n#include "b.ltx"\n',
                encoding="cp1251",
            )
            source_a.write_text("[w]\ncost = 100\n", encoding="cp1251")
            source_b.write_text("[w]\ncost = 200\n", encoding="cp1251")

            services, forest = self._services(d, cfg, root)
            project = ProjectService(Path(d) / "projects")
            project.create("Conflict", save_mode="root")
            project.update_draft(source_a, "[w]\ncost = 300\n")
            project.update_draft(source_b, "[w]\ncost = 400\n")

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            item = preview.items[0]
            self.assertEqual(item.kind, "root")
            self.assertTrue(
                any(
                    warning.code == "merge_key_conflict"
                    for warning in item.plan.warnings
                )
            )
            self.assertIn("cost = 400", item.generated.text)
            self.assertNotIn("cost = 300", item.generated.text)
            self.assertTrue(
                any("Файлов: 2" in note for note in item.notes),
                item.notes,
            )

    def test_root_structural_conflict_blocks(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root = cfg / "system.ltx"
            source_a = cfg / "a.ltx"
            source_b = cfg / "b.ltx"
            root.write_text(
                '[system]\n#include "a.ltx"\n#include "b.ltx"\n',
                encoding="cp1251",
            )
            source_a.write_text(
                "[a]\nx = 1\n[b]\ny = 1\n",
                encoding="cp1251",
            )
            source_b.write_text("[b]\ny = 2\n", encoding="cp1251")

            services, forest = self._services(d, cfg, root)
            project = ProjectService(Path(d) / "projects")
            project.create("Structural", save_mode="root")
            project.update_draft(source_a, "[a]\nx = 1\n")
            project.update_draft(source_b, "[b]\ny = 3\n")

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 1)
            item = preview.items[0]
            self.assertFalse(item.ok)
            self.assertIsNone(item.generated)
            self.assertTrue(
                any(
                    issue.code == "merge_deleted_section_edit"
                    for issue in item.plan.errors()
                ),
                [(issue.code, issue.message) for issue in item.plan.errors()],
            )

    def test_root_different_roots_produces_separate_items(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "gamedata" / "configs"
            cfg.mkdir(parents=True)
            root_a = cfg / "system.ltx"
            root_b = cfg / "other.ltx"
            source_a = cfg / "a.ltx"
            source_b = cfg / "b.ltx"
            root_a.write_text(
                '[system]\n#include "a.ltx"\n',
                encoding="cp1251",
            )
            root_b.write_text(
                '[other]\n#include "b.ltx"\n',
                encoding="cp1251",
            )
            source_a.write_text("[w]\ncost = 1\n", encoding="cp1251")
            source_b.write_text("[w]\ncost = 2\n", encoding="cp1251")

            services, forest = self._services(d, cfg, root_a)
            project = ProjectService(Path(d) / "projects")
            project.create("Roots", save_mode="root")
            project.update_draft(source_a, "[w]\ncost = 3\n")
            project.update_draft(source_b, "[w]\ncost = 4\n")

            preview = project.build_preview(services.patch, forest)

            self.assertEqual(len(preview.items), 2)
            self.assertTrue(all(item.ok for item in preview.items))
            self.assertEqual(
                {item.kind for item in preview.items},
                {"root"},
            )
            names = {
                item.generated.files[0].relative_path.name
                for item in preview.items
            }
            self.assertEqual(len(names), 2)
            self.assertTrue(
                all(
                    name.startswith("mod_") and name.endswith("_roots.ltx")
                    for name in names
                ),
                names,
            )
            self.assertTrue(any("system" in name for name in names), names)
            self.assertTrue(any("other" in name for name in names), names)

    def test_project_name_is_confined_to_base(self):
        names = [
            "../evil",
            "a/b",
            "a\\b",
            "C:\\abs",
            ".",
            "..",
        ]
        for name in names:
            with self.subTest(name=name):
                with tempfile.TemporaryDirectory() as d:
                    base = Path(d) / "projects"
                    service = ProjectService(base)
                    project = service.create(name)
                    root = project.root_dir.resolve()
                    self.assertTrue(root.is_relative_to(base.resolve()))
                    self.assertNotIn("/", project.root_dir.name)
                    self.assertNotIn("\\", project.root_dir.name)
                    self.assertNotIn(project.root_dir.name, {".", ".."})
                    service.close()

        with tempfile.TemporaryDirectory() as d:
            service = ProjectService(Path(d) / "projects")
            for name in ("", "   "):
                with self.subTest(name=name):
                    with self.assertRaises(ProjectError):
                        service.create(name)

    def test_project_does_not_modify_source_file(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / "projects"
            source = Path(d) / "a.ltx"
            original = "[a]\nx = 1\n"
            source.write_text(original, encoding="windows-1251")

            service = ProjectService(base)
            service.create("Read only")
            service.update_draft(source, "[a]\nx = 2\n")
            service.save_draft(source)
            service.close()

            self.assertEqual(
                source.read_text(encoding="windows-1251"),
                original,
            )


if __name__ == "__main__":
    unittest.main()
