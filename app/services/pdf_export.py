"""Keep verified outputs private to a review session until the user publishes them."""
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.models import DocumentError
from app.services.documents import Output, check_stop
from app.services.toolkit import toolkit


@dataclass
class PreparedPdfExport:
    output: Output
    staging: TemporaryDirectory
    sources: dict[Path, Path]

    def discard(self):
        self.staging.cleanup()

    def publish(self, stop):
        files = self.output.publish(Path(self.staging.name), stop)
        # Output publishes regular files in filename order and resolves conflicts atomically.
        files.source_by_output = dict(zip(files, (self.sources[p] for p in sorted(self.sources, key=lambda p: p.name))))
        return files


def prepare_export(operation, batches, directory, expression, password, region, angle, label, settings, stop, progress):
    output = Output(directory)
    prepared = PreparedPdfExport(output, TemporaryDirectory(prefix=".dcpro-preview-", dir=directory), {})
    previous = -1
    try:
        for index, batch in enumerate(batches):
            def update(done, total):
                nonlocal previous
                check_stop(stop)
                value = round(1000 * (index + done / max(1, total)) / len(batches))
                if value > previous:
                    progress(value, 1000)
                    previous = value

            try:
                files = toolkit(operation, batch, Path(prepared.staging.name), expression, password, region,
                                angle, label, stop, update, settings=settings)
            except DocumentError as error:
                if len(batches) == 1:
                    raise
                raise DocumentError(f"{batch[0].name} · {error}") from error
            prepared.sources.update(dict.fromkeys(files, batch[0]))
        check_stop(stop)
        return prepared
    except BaseException:
        prepared.discard()
        raise
