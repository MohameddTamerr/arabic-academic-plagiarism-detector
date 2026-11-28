"""Offline diagnostic for the actual frozen runtime, without authorship claims."""
import json
from pathlib import Path
import socket
import sys
import time


def main():
    output = Path(sys.argv[-1]).resolve()
    if output.exists():
        raise ValueError('Diagnostic output must be a new file')
    # Diagnostic inference is explicitly requested; it never enables production AI.
    def no_network(*args, **kwargs):
        raise RuntimeError('External network unavailable during runtime diagnostic')
    socket.socket.connect = no_network
    socket.create_connection = no_network
    import config
    import numpy as np
    from plagiarism_detector.preprocessing.camel_adapter import is_camel_available, camel_tokenize_words
    from plagiarism_detector.detection.semantic_matcher import compute_embeddings
    from plagiarism_detector.ai_detection.sequence_research import SequenceResearchAdapter, file_sha256
    started = time.perf_counter()
    assert is_camel_available()
    assert camel_tokenize_words('دراسة عربية موثقة.')
    query = compute_embeddings(['حماية الحقوق والالتزام بالقانون'], role='query')
    assert query is not None and np.asarray(query).shape == (1, 384)
    directory = config.BUNDLE_DIR / 'models/ai_classifier/nawaf_int8'
    adapter = SequenceResearchAdapter(directory,
        file_hashes=json.loads((directory / 'hashes_nawaf.json').read_text(encoding='utf-8')),
        label_mapping={0: 'HUMAN', 1: 'AI_GENERATED'}, mapping_evidence='publisher model card; research only',
        onnx_artifact=directory / 'nawaf_int8.onnx', onnx_mode='int8',
        onnx_manifest_sha256=file_sha256(directory / 'nawaf_int8.onnx.manifest.json'), batch_size=2)
    text = 'تتناول هذه الدراسة حماية الحقوق ومراجعة الأدلة وتوثيق المصادر العلمية.'
    paragraphs = [{'paragraph_id': i, 'page_number': i // 3 + 1,
                   'text': text, 'start_offset': i * 100, 'end_offset': i * 100 + len(text)}
                  for i in range(9)]
    paragraphs += [{'paragraph_id': 9, 'text': ''}, {'paragraph_id': 10, 'text': text * 150}]
    results = adapter.analyze(paragraphs)
    assert len(results) == len(paragraphs)
    assert all(r['status'] == 'experimental_score' for r in results[:9])
    assert results[9]['status'] == 'not_analyzed'
    assert results[10]['truncated'], 'Long research input must disclose token truncation'
    assert all(r['research_only'] and not r['calibrated'] for r in results)
    tfidf_file = config.BUNDLE_DIR / 'models/ai_classifier/domain_robust_stylometric_tfidf.joblib'
    if tfidf_file.is_file():
        from plagiarism_detector.ai_detection.hybrid_ensemble import DebiasedTfidfAdapter
        deb = DebiasedTfidfAdapter(tfidf_file)
        deb_res = deb.analyze([{'text': text * 3}])
        assert len(deb_res) == 1 and deb_res[0]['status'] == 'SCORED'
    evidence = {'external_socket_connects_blocked': True, 'camel_available': True,
                'e5_shape': list(np.asarray(query).shape), 'e5_model': config.SEMANTIC_MODEL_IDENTIFIER,
                'nawaf_backend': adapter.provenance()['backend'], 'paragraphs_submitted': len(paragraphs),
                'paragraphs_returned': len(results), 'experimental_scored': 10,
                'empty_abstained': 1, 'long_input_truncation_disclosed': True,
                'production_ai_validation': 'no_validated_model', 'seconds': time.perf_counter() - started}
    adapter.close()
    with output.open('x', encoding='utf-8') as stream:
        json.dump(evidence, stream, indent=2)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
