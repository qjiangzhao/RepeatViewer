from pathlib import Path
from types import SimpleNamespace
import repeatviewer.database_settings as ds
from repeatviewer.project import BlastDatabase
from repeatviewer.job_options import MapOptions
from repeatviewer.views import map_reference_dialog as mrd
from PySide6.QtWidgets import QApplication, QMenu

app = QApplication.instance() or QApplication([])

def test_db_menu(tmp_path, monkeypatch):
    genome = tmp_path / "genome.fa"; genome.write_text(">g\nACGT\n")
    dbfa = tmp_path / "beet.fa"; dbfa.write_text(">b\nACGT\n")
    other = tmp_path / "te.fa"; other.write_text(">t\nACGT\n")
    db = BlastDatabase(name="Beet", source_fasta=dbfa, db_prefix_path=tmp_path / "beet")
    monkeypatch.setattr(ds, "load_blast_databases_from_settings", lambda: [db])
    proj = SimpleNamespace(blast_databases=[db], managed_genomes=[])
    # saved DB reference is not remembered -> opens on Reference genome
    d = mrd.MapReferenceDialog(initial=MapOptions(reference_fasta=str(dbfa)), project_genome=genome, project=proj)
    assert str(d._reference.path()) == str(genome.resolve())
    # browsed file is still remembered
    d2 = mrd.MapReferenceDialog(initial=MapOptions(reference_fasta=str(other)), project_genome=genome, project=proj)
    assert str(d2._reference.path()) == str(other.resolve())
    # menu lists genome + DB + Manage; picking DB fills reference
    captured = {}
    def fake_exec(self, *a):
        captured["texts"] = [x.text() for x in self.actions() if not x.isSeparator()]
        [x for x in self.actions() if x.text() == "Beet"][0].trigger()
    monkeypatch.setattr(mrd, "QMenu", type("M", (QMenu,), {"exec": fake_exec}))
    d._reference._extra_btn.click()
    assert captured["texts"] == ["Reference genome: genome.fa", "Beet", "Manage Database…"]
    assert str(d.options().reference_fasta) == str(dbfa.resolve())
    # Manage Database pick callback
    d._on_database_picked(db)
    assert str(d._reference.path()) == str(dbfa.resolve())
