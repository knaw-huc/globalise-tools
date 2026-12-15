#!/usr/bin/env python3
import argparse
import copy
import glob
import hashlib
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from itertools import groupby
from multiprocessing import Value
from typing import Tuple, Any, Optional

import cassis as cas
import multiprocess as mp
import orjson
import pagexml.parser as px
from cassis.typesystem import FeatureStructure
from icecream import ic
from intervaltree import Interval, IntervalTree
from loguru import logger
from tqdm import tqdm

import globalise_tools.git_tools as git
import globalise_tools.tools as gt
import globalise_tools.url_factory as uf
from globalise_tools.creator import CreatorFactory
from globalise_tools.events import (
    NER_DATA_DICT, place_roles, time_roles,
    event_uri_prefix, NerData, THESAURUS_LABEL_TO_URI,
)
from globalise_tools.logger_tools import log_writing_file, log_reading_file
from globalise_tools.model import ImageData, Offset
from globalise_tools.tools import inv_nr_sort_key

THIS_SCRIPT_PATH = "scripts/" + os.path.basename(__file__)

counter = Value('i', 0)
id_counter = Value('i', 1)
total = Value('i', 0)
start_time = Value('f', 0)

# MANIFEST_BASE_URL = "https://brambg.github.io/static-file-server/globalise"
MANIFEST_BASE_URL = "https://globalise-mirador.tt.di.huc.knaw.nl/globalise"
# MANIFEST_BASE_URL = "http://localhost:8000/globalise"
PRESENTATION_VERSION = 3


@dataclass
class Quant:
    value: str
    unit: Optional[str] = None
    unit_name: Optional[str] = None


def show_progress(future) -> None:
    with counter.get_lock():  # Ensure thread-safe increment
        counter.value += 1
        percentage_done = 100 * (counter.value / total.value)
        now = time.perf_counter()
        seconds_since_start = now - start_time.value
        average_time_per_inv = seconds_since_start / counter.value
        eta = total.value * average_time_per_inv
        seconds_remaining = gt.seconds_to_hhmmss(eta - seconds_since_start)
        logger.info(
            f"finished inventory {counter.value}/{total.value} ("
            f"{percentage_done:.2f}% done); estimated time remaining: "
            f"{seconds_remaining}",
        )
        # logger.info(f"all circuits closed: {CircuitBreakerMonitor.all_closed()}")


class XMIProcessor:
    max_fix_len = 20

    def __init__(
        self,
        typesystem,
        document_data,
        commit_id: str,
        xmi_path: str,
        htr_offset: dict[str, Offset],
        event_mapping: dict[str, Any],
        presentation_version: int = 2,
        time_span: dict[str, str] = None,
    ) -> None:
        self.event_mapping = event_mapping
        self.time_span = time_span
        self.typesystem = typesystem
        self.document_data = document_data
        self.xmi_path = xmi_path
        self.commit_id = commit_id
        self.presentation_version = presentation_version
        log_reading_file(xmi_path)
        with open(xmi_path, 'rb') as f:
            self.cas = cas.load_cas_from_xmi(f, typesystem=self.typesystem)
        self.text = self.cas.get_sofa().sofaString
        self.text_len = len(self.text)
        self.htr_word_offset = htr_offset
        self.normalized_word_offset = {}
        self.creator_factory = CreatorFactory(
            script_paths=[THIS_SCRIPT_PATH],
            commit_id=commit_id,
        )
        md5 = hashlib.md5(self.text.encode()).hexdigest()
        # ic(md5)
        data = None
        path_parts = xmi_path.split('/')
        base_name = path_parts[-1].replace('.xmi', '')

        self.document_id = base_name
        self.inventory_id = self.document_id.split("_")[2]
        for k, v in document_data.items():
            if v['plain_text_md5'] == md5:
                self.document_id = k
                data = v
        self.event_argument_entity_dict = {}
        # source_list = [d['plain_text_source'] for d in document_data.values() if d[
        # 'plain_text_md5'] == md5]
        if data:
            self.plain_text_source = data['plain_text_source']
            self.htr_text_source = data['plain_text_source'].replace(
                "page-normalized",
                "page-htr",
            )
            self.itree = IntervalTree([Interval(*iv) for iv in data['text_intervals']])
        else:
            # logger.error(f"No document data found for {xmi_path}, using placeholder
            # target source")
            raise Exception(f"No document data found for {xmi_path}")
            # # todo: create plain_text_source and itree
            # self.plain_text_source = "urn:example:placeholder"
            # self.itree = IntervalTree()

    def text(self) -> str:
        return self.text

    def get_named_entity_annotations(self) -> list:
        entity_annotations = [a for a in self.cas.views[0].get_all_annotations() if
            a.type.name == "de.tudarmstadt.ukp.dkpro.core.api.ner.type.NamedEntity"
            and a.value]
        web_annotations = []
        for a in entity_annotations:
            named_entity_annotation = self._as_web_annotation(
                a,
                self._named_entity_body(a),
                is_entity_annotation=True,
            )
            web_annotations.append(named_entity_annotation)
            # ner_data = NER_DATA_DICT[a['value']]¬
            # entity_type = ner_data['entity_type']
            # body_type = ner_data['body_type']
            # inference_annotation = self._entity_inference_annotation(
            # named_entity_annotation, entity_type, a.xmiID)
            # web_annotations.append(inference_annotation)
        return web_annotations

    # def get_iiif_annotations(self) -> list:
    #     entity_annotations = [a for a in self.cas.views[0].get_all_annotations() if
    #                           a.type.name ==
    #                           "de.tudarmstadt.ukp.dkpro.core.api.ner.type.NamedEntity" and a.value]
    #     iiif_annotations = []
    #     for a in entity_annotations:
    #         entity_type = NER_DATA_DICT[a['value']]['entity_type']
    #         annotation = self._as_iiif_annotation(a, entity_type,
    #         self.presentation_version)
    #         iiif_annotations.append(annotation)
    #
    #     event_annotations = [a for a in self.cas.views[0].get_all_annotations() if
    #                          a.type.name == "webanno.custom.SemPredGLOB"]
    #     for a in event_annotations:
    #         annotation = self._as_iiif_annotation(a, f"{a['relationtype']}:{a[
    #         'category']}", self.presentation_version)
    #         iiif_annotations.append(annotation)
    #
    #     return iiif_annotations

    def get_event_annotations(self) -> list:
        event_annotations = [a for a in self.cas.views[0].get_all_annotations() if
            a.type.name == "webanno.custom.SemPredGLOB"]
        web_annotations = []
        for event_annotation in event_annotations:
            event_argument_annotation_ids = []
            event_linking_annotation_ids = []
            event_predicate_body = self._event_predicate_body(event_annotation)
            if event_predicate_body:
                event_web_annotation = self._as_web_annotation(
                    feature_structure=event_annotation,
                    body=event_predicate_body,
                    is_entity_annotation=False,
                )
                web_annotations.append(event_web_annotation)
            else:
                event_web_annotation = None

            argument_annotations = []
            if event_annotation['arguments']:
                for argument_annotation in event_annotation['arguments']['elements']:
                    argument_annotations.append(argument_annotation)
                    event_argument_web_annotation = \
                        self._as_web_annotation(
                            feature_structure=argument_annotation,
                            body=self._event_argument_body(),
                            is_entity_annotation=False,
                        )
                    event_argument_annotation_ids.append(
                        event_argument_web_annotation['id'],
                    )
                    raw_target_entity = event_argument_web_annotation['target'][0][
                        'selector'
                    ][0]['exact']
                    target_entity = re.sub(
                        r"[^a-z0-9]+",
                        "_",
                        raw_target_entity.lower(),
                    ).strip("_")
                    self.event_argument_entity_dict[argument_annotation.xmiID] = (
                        target_entity
                    )

                    web_annotations.append(event_argument_web_annotation)
                    if event_web_annotation:
                        link_web_annotation = self._as_event_link_web_annotation(
                            argument_identifier=f"{event_uri_prefix}"
                                                f"{argument_annotation['role']}",
                            event_annotation_uri=event_web_annotation['id'],
                            argument_annotation_uri=event_argument_web_annotation['id'],
                        )
                        web_annotations.append(link_web_annotation)
                        event_linking_annotation_ids.append(link_web_annotation['id'])

            # if event_web_annotation:
            #     web_annotations.append(
            #         self._event_inference_annotation(
            #             event_annotation=event_annotation,
            #             event_predicate_annotation=event_web_annotation,
            #             event_argument_annotation_ids=event_argument_annotation_ids,
            #             event_linking_annotation_ids=event_linking_annotation_ids
            #         )
            #     )

        return web_annotations

    def get_event_argument_annotations(self) -> list:
        return [self._as_web_annotation(
            a,
            self._event_argument_body(),
            is_entity_annotation=False,
        )
            for a in self.cas.views[0].get_all_annotations()
            if a.type.name == "webanno.custom.SemPredGLOBArgumentsLink"]

    def store_normalized_word_offsets(self, path: str) -> None:
        log_writing_file(path)
        with open(path, "wb") as f:
            f.write(orjson.dumps(self.normalized_word_offset))

    def _get_prefix(self, a) -> str:
        if not a:
            return ""
        extended_prefix_begin = max(0, a['begin'] - self.max_fix_len * 2)
        extended_prefix = self.text[extended_prefix_begin:a['begin']].lstrip().replace(
            '\n',
            ' ',
        )
        first_space_index = extended_prefix.rfind(' ', 0, self.max_fix_len)
        if first_space_index != -1:
            prefix = extended_prefix[first_space_index + 1:]
        else:
            prefix = extended_prefix
        return prefix

    def _get_suffix(self, a) -> str:
        if not a:
            return ""
        extended_suffix_end = min(self.text_len, a['end'] + self.max_fix_len * 2)
        extended_suffix = self.text[a['end']:extended_suffix_end].rstrip().replace(
            '\n',
            ' ',
        )
        last_space_index = extended_suffix.rfind(' ', 0, self.max_fix_len)
        if last_space_index != -1:
            suffix = extended_suffix[:last_space_index]
        else:
            suffix = extended_suffix
        return suffix

    def _as_web_annotation(
        self,
        feature_structure: FeatureStructure,
        body,
        is_entity_annotation: bool = True,
    ) -> dict[
        str, Any,
    ]:
        if is_entity_annotation:
            ap_type = uf.AnnotationPageType.ENTITIES
        else:
            ap_type = uf.AnnotationPageType.EVENTS
        anno_id = self._annotation_id(feature_structure.xmiID, ap_type)
        original_fs = feature_structure
        if feature_structure['begin'] is None:
            feature_structure = feature_structure['target']
        if not feature_structure:
            ic(original_fs)
            logger.error("missing feature_structure")
            exact = ""
        else:
            exact = feature_structure.get_covered_text()
        text_quote_selector = {
            "type": "TextQuoteSelector",
            "exact": exact,
        }
        prefix = self._get_prefix(feature_structure)
        if prefix:
            text_quote_selector['prefix'] = prefix
        suffix = self._get_suffix(feature_structure)
        if suffix:
            text_quote_selector['suffix'] = suffix
        feature_structure_begin = feature_structure['begin']
        feature_structure_end = feature_structure['end']
        targets = [
            {
                "type": "SpecificResource",
                "source": {
                    "id": self.plain_text_source,
                    "type": ["DigitalObject", "Annotation"],
                },
                "selector": [
                    text_quote_selector,
                    {
                        "type": "TextPositionSelector",
                        "start": feature_structure_begin,
                        "end": feature_structure_end,
                    },
                ],
            },
        ]
        overlapping_intervals = self.itree[
            feature_structure_begin:feature_structure_end
        ]
        # logger.info(f"source interval: [{nea.begin},{nea.end}] {
        # nea.get_covered_text()}")
        # overlap_size = len(overlapping_intervals)
        # if overlap_size > 1:
        #     logger.warning(
        #         f"{overlap_size} overlapping intervals for [{
        #         feature_structure_begin}:{feature_structure_end}]!")
        image_data_list = []
        htr_start = 99999999
        htr_end = 0
        overlapping_word_ids = []
        overlapping_word_lengths = {}
        for iv in sorted(list(overlapping_intervals)):
            iv_begin, iv_end, iv_data = iv
            # logger.info(f"overlapping interval: [{iv_begin},{iv_end}]")
            # canvas_id = iv_data["canvas_id"]
            canvas_id = uf.canvas_url(self.document_id)
            coords = iv_data["coords"]
            # manifest_uri = re.sub(r"/canvas/.*$", "", canvas_id)
            manifest_uri = uf.manifest_url(self.inventory_id)
            xywh = self._to_xywh(coords)
            iiif_base_uri = iv_data["iiif_base_uri"]
            image_data = ImageData(
                canvas_id,
                iiif_base_uri,
                manifest_uri,
                xywh,
                coords,
            )
            image_data_list.append(image_data)

            word_id = iv_data["word_id"]
            overlapping_word_ids.append(word_id)
            htr_offset = self.htr_word_offset[word_id]
            htr_start = min(htr_start, htr_offset.begin)
            htr_end = max(htr_end, htr_offset.end)
            overlapping_word_lengths[word_id] = htr_offset.end - htr_offset.begin
            annotation_page_id = (
                f"{uf.URI_BASE_PATTERN}annotations:transcriptions:{self.document_id}"
            )
            targets.append({
                "id": f"{annotation_page_id}#{word_id}",
                "type": "Annotation",
                "partOf": {
                    "id": annotation_page_id,
                    "type": "AnnotationPage",
                },
            })

        if htr_end > 0:
            # calculate normalized text positions for overlapping words
            targets_with_selector = [t for t in targets if "selector" in t]
            normalized_text_position_selector = targets_with_selector[-1]["selector"][1]
            normalized_start = int(normalized_text_position_selector["start"])
            normalized_end = int(normalized_text_position_selector["end"])
            begin = normalized_start
            for w in overlapping_word_ids[:-1]:
                word_length = overlapping_word_lengths[w]
                self.normalized_word_offset[w] = Offset(
                    begin=begin,
                    end=(begin + word_length),
                )
                begin += word_length + 1
            # set last word offset
            last_overlapping_word_id = overlapping_word_ids[-1]
            word_length = overlapping_word_lengths[last_overlapping_word_id]
            self.normalized_word_offset[last_overlapping_word_id] = Offset(
                begin=(normalized_end - word_length),
                end=normalized_end,
            )

            targets.append({
                "type": "SpecificResource",
                "source": {
                    "id": self.htr_text_source,
                    "type": ["DigitalObject", "Annotation"],
                },
                "selector": [
                    text_quote_selector,
                    {
                        "type": "TextPositionSelector",
                        "start": htr_start,
                        "end": htr_end,
                    },
                ],
            })
        # else:
        #     ic(overlapping_intervals, exact, feature_structure_begin,
        #     feature_structure_end)
        #     # targets.append({
        #     #     "type": "SpecificResource",
        #     #     "source": {}
        #     # })
        grouped_image_data = groupby(image_data_list, key=lambda x: x.canvas_id)
        for canvas_id, image_data_groups in grouped_image_data:
            image_data_list = [i for i in image_data_groups]
            iiif_base_uri = image_data_list[0].iiif_base_uri
            manifest_uri = image_data_list[0].manifest_uri
            xywh = [d.xywh for d in image_data_list]

            targets.extend(self._image_targets(iiif_base_uri, xywh))
            targets.append(self._image_selector_target(iiif_base_uri, xywh))
            targets.append(self._canvas_target(canvas_id, xywh, manifest_uri))

        context_addition = {"iiif": "http://iiif.io/api/presentation/3#"}
        if is_entity_annotation:
            context_addition |= {
                "ner": "https://id.globalise.nl/hdl:20.500.14722/thesaurus:",
            }
            creator_label = ("Creation of Web Annotations from NER output in XMI "
                             "format (generated by the GLOBALISE NER model).")
        else:
            creator_label = ("Creation of Web Annotations from Event Recognition "
                             "output in XMI format (generated by the GLOBALISE Event "
                             "Recognition model).")

        return {
            "@context": [
                "https://linked.art/ns/v1/linked-art.json",
                "https://id.globalise.nl/hdl:20.500.14722/contexts/globalise.json",
                "http://www.w3.org/ns/anno.jsonld",
                # after linked-art because it also defines "created"
                context_addition,
            ],
            "id": anno_id,
            "type": ["Annotation", "DigitalObject"],
            "created": datetime.today().isoformat(),
            "created_by": self.creator_factory.creator(label=creator_label),
            "motivation": "classifying",
            "body": body,
            "target": targets,
        }

    def _as_iiif_annotation(
        self, feature_structure: FeatureStructure, entity_type: str,
        presentation_version: int = 2,
    ) -> dict[str, object]:
        original_fs = feature_structure
        if feature_structure['begin'] is None:
            feature_structure = feature_structure['target']
        if not feature_structure:
            ic(original_fs)
            logger.error("missing feature_structure")
            text = ""
        else:
            text = feature_structure.get_covered_text()
        feature_structure_begin = feature_structure['begin']
        feature_structure_end = feature_structure['end']
        overlapping_intervals = self.itree[
            feature_structure_begin:feature_structure_end
        ]
        # logger.info(f"source interval: [{nea.begin},{nea.end}] {
        # nea.get_covered_text()}")
        overlap_size = len(overlapping_intervals)
        # ic(feature_structure_begin, feature_structure_end, overlap_size)
        image_data_list = []
        for iv in sorted(list(overlapping_intervals)):
            iv_begin, iv_end, iv_data = iv
            # logger.info(f"overlapping interval: [{iv_begin},{iv_end}]")
            canvas_id = iv_data["canvas_id"]
            coords = iv_data["coords"]
            manifest_uri = uf.manifest_url(self.inventory_id)
            xywh = self._to_xywh(coords)
            iiif_base_uri = iv_data["iiif_base_uri"]
            image_data = ImageData(
                canvas_id,
                iiif_base_uri,
                manifest_uri,
                xywh,
                coords,
            )
            image_data_list.append(image_data)
        grouped_image_data = groupby(image_data_list, key=lambda x: x.canvas_id)
        manifest_uri = []
        canvas_ids = []
        svg_list = []
        xywh_list = []
        for canvas_id, image_data_groups in grouped_image_data:
            canvas_ids.append(canvas_id)
            image_data_list = [i for i in image_data_groups]
            manifest_uri = [d.manifest_uri for d in image_data_list][0]
            xywh = [d.xywh for d in image_data_list]
            coords = [d.coords for d in image_data_list]
            svg_list.append(self._svg_selector(coords_list=coords, xywh_list=xywh))
            xywh_list.extend(xywh)
        if canvas_ids:
            canvas_url = canvas_ids[0]
        else:
            canvas_url = "TODO"
        if xywh_list:
            xywh = xywh_list[0]
        else:
            xywh = "TODO"
        if svg_list:
            svg = svg_list[0]
        else:
            svg = "TODO"
        if manifest_uri:
            manifest = manifest_uri[0]
        else:
            manifest = "TODO"

        printable_entity_type = entity_type.replace(
            f'{uf.URI_BASE_PATTERN}entityType:',
            "",
        )
        if presentation_version == 2:
            return self._version_2_annotation(
                canvas_url,
                manifest,
                printable_entity_type,
                svg,
                text,
                xywh,
            )
        elif presentation_version == 3:
            return self._version_3_annotation(
                canvas_url,
                printable_entity_type,
                svg,
                text,
            )
        else:
            raise Exception(f"unknown presentation_version: {presentation_version}")

    @staticmethod
    def _version_2_annotation(
        canvas_url,
        manifest,
        printable_entity_type,
        svg,
        text,
        xywh,
    ) -> dict[str, Any]:
        return {
            "@id": f"urn:example:globalise:annotation:{uuid.uuid4()}",
            # "@id": uf.annotation_url(uf.AnnotationPageType.ENTITIES,sel),
            "@type": "oa:Annotation",
            "motivation": [
                "oa:commenting",
                "oa:Tagging",
            ],
            "on": [
                {
                    "@type": "oa:SpecificResource",
                    "full": canvas_url,
                    "selector": {
                        "@type": "oa:Choice",
                        "default": {
                            "@type": "oa:FragmentSelector",
                            "value": f"xywh={xywh}",
                        },
                        "item": {
                            "@type": "oa:SvgSelector",
                            "value": svg,
                        },
                    },
                    "within": {
                        "@id": manifest,
                        "@type": "sc:Manifest",
                    },
                },
            ],
            "resource": [
                {
                    "@type": "dctypes:Text",
                    "format": "text/html",
                    "chars": text,
                },
                {
                    "@type": "oa:Tag",
                    "format": "text/html",
                    "chars": printable_entity_type,
                },
            ],
        }

    @staticmethod
    def _version_3_annotation(canvas_id, printable_entity_type, svg, text) -> dict[
        str,
        str | list | dict[str, object],
    ]:
        body = [
            {
                "type": "TextualBody",
                "language": "nl",
                "value": text,
            },
        ]
        for value in printable_entity_type.split(':'):
            body.append({
                "type": "TextualBody",
                "purpose": "tagging",
                "value": value,
            })
        return {
            "@context": "http://iiif.io/api/presentation/3/context.json",
            "id": f"urn:example:globalise:annotation:{uuid.uuid4()}",
            "type": "Annotation",
            "motivation": "commenting",
            "body": body,
            "target": {
                "source": canvas_id,
                "selector": {
                    "type": "SvgSelector",
                    "value": svg,
                },
            },
        }

    def _named_entity_body(self, feature_structure: FeatureStructure) -> list:
        entity_id = feature_structure.value
        ner_data = NER_DATA_DICT[entity_id]
        body_type = ner_data.body_type
        covered_text = feature_structure.get_covered_text()
        if str(entity_id) == "LOC_ADJ":
            aBody = self._as_appellative_status_body(ner_data, covered_text)
            c_data = copy.deepcopy(ner_data)
            c_data.body_type = "ClassificatoryStatus"
            c_data.classificatory_subject = 'PersistentItem'
            cBody = self._as_classificatory_status_body(c_data, covered_text, False)
            return [aBody, cBody]
        elif body_type == "AppellativeStatus":
            return [self._as_appellative_status_body(ner_data, covered_text)]
        elif body_type == "ClassificatoryStatus":
            return [self._as_classificatory_status_body(ner_data, covered_text)]
        elif body_type == "Dimension":
            return [self._as_dimension_body(ner_data, covered_text)]
        else:
            raise Exception(f"unknown body_type: {body_type}")

    def _as_appellative_status_body(self, ner_data: NerData, covered_text: str) -> dict[
        str,
        object,
    ]:
        return self._as_base_ner_body(ner_data, "appellative_status") | {
            "label": covered_text,
            "has_appellative_subject": {
                "id": self._new_id(ner_data.appellative_subject),
                "type": ner_data.appellative_subject,
                "_label": covered_text,
                "classified_as": {
                    "id": THESAURUS_LABEL_TO_URI[ner_data.thesaurus_label],
                    "type": "Type",
                    "_label": ner_data.thesaurus_label,
                },
            },
            "ascribes_appellative_relation": {
                "id": "http://www.cidoc-crm.org/cidoc-crm/P1_is_identified_by",
                "type": "Type",
                "_label": "P1 is identified by",
            },
            "ascribes_appellation": {
                "type": "Name",
                "content": covered_text,
            },
        }

    def _as_classificatory_status_body(
        self,
        ner_data: NerData,
        covered_text: str,
        add_classified_as: bool = True,
    ) -> dict[str, object]:
        classified_as = {
            "id": THESAURUS_LABEL_TO_URI[ner_data.thesaurus_label],
            "type": "Type",
            "_label": ner_data.thesaurus_label,
        }
        subject: dict[str, Any] = {
            "id": self._new_id(ner_data.classificatory_subject),
            "type": ner_data.classificatory_subject,
            "_label": covered_text,
        }
        if add_classified_as:
            subject["classified_as"] = classified_as
        return self._as_base_ner_body(ner_data, "classificatory_status") | {
            "label": covered_text,
            "has_classificatory_subject": subject,
            "ascribes_classification_relation": {
                "id": "http://www.cidoc-crm.org/cidoc-crm/P2_has_type",
                "type": "Type",
                "_label": "P2 has type",
            },
        }

    def _as_dimension_body(self, ner_data: NerData, covered_text: str) -> dict[
        str,
        object,
    ]:
        base = self._as_base_ner_body(ner_data, "dimension")
        parts = covered_text.split()
        if len(parts) > 1:
            quant = self._split_cmty_quant(covered_text)
            return base | {
                "value": quant.value,
                "unit": {
                    "id": f"{self._new_id("unit")}",
                    "type": "ExchangeUnit",
                    "_label": quant.unit,
                    "classified_as": {
                        "id": "https://id.globalise.nl/hdl:20.500.14722/thesaurus"
                              ":958ac1ab-945b-45e6-ac01-07830f6eb750",
                        "type": "Type",
                        "_label": "Exchange Unit",
                    },
                },
            }
        else:
            value = covered_text
            return base | {"value": value}
        # return self._as_base_ner_body(ner_data, "dimension") | {
        #     "value": value
        # }

    @staticmethod
    def _split_cmty_quant(cmty_quant: str) -> Quant:
        parts = cmty_quant.split()

        last_digit_part_index = -1

        # Iterate backwards to find the index of the last word with a digit (0-9) or
        # without alphabet characters
        for i, word in reversed(list(enumerate(parts))):
            if any(char.isdigit() for char in word) or not any(
                    char.isalpha() for char in word
            ):
                last_digit_part_index = i
                break

        # Determine the split point
        if last_digit_part_index == -1:
            # No digits found anywhere in the string
            split_index = 0
        else:
            # The split occurs immediately AFTER the last digit-containing word
            split_index = last_digit_part_index + 1

        # Split the list based on the calculated index
        # Number part: words from the beginning up to the split index (exclusive).
        # This includes any descriptive words that precede the number.
        number_words_final = parts[:split_index]
        # Unit part: words from the split index to the end.
        unit_words_final = parts[split_index:]

        # Join the words back into strings
        number_part_str = " ".join(number_words_final)
        unit_part_str = " ".join(unit_words_final)

        # if not number_part_str:
        #     number_part_str = unit_part_str
        #     unit_part_str = ""

        if not unit_part_str:
            if number_part_str.startswith("ƒ"):
                unit_part_str = "ƒ"
                number_part_str = number_part_str[1:].strip()

            if number_part_str.startswith("rd„s"):
                unit_part_str = "Rijksdaalder"
                number_part_str = number_part_str[4:].strip()

            if number_part_str.startswith("rp„"):
                unit_part_str = "Rupees"
                number_part_str = number_part_str[3:].strip()

        if unit_part_str.lower() == "rd„s":
            unit_part_str = "Rijksdaalder"

        if unit_part_str.lower() == "rp„":
            unit_part_str = "Rupees"

        unit_name = unit_part_str.replace(" ", "-").lower()

        return Quant(number_part_str, unit_part_str, unit_name)

    def _as_base_ner_body(self, ner_data: NerData, base_name: str) -> dict[str, object]:
        return {
            "id": self._new_id(base_name),
            "type": ner_data.body_type,
            "timespan": self.time_span,
            "classified_as": {
                "id": f"ner:{ner_data.id.lower()}",
                "type": "Type",
                "_label": ner_data.label,
            },
        }

    # @staticmethod
    # def _named_entity_body0(feature_structure: FeatureStructure) -> list[dict[str,
    # str | dict[str, object]]]:
    #     entity_id = feature_structure.value
    #     ner_data = NER_DATA_DICT[entity_id]
    #     return [
    #         {
    #             "type": "SpecificResource",
    #             "source": {
    #                 "id": ner_data.id,
    #                 "_label": ner_data.label
    #             }
    #         }
    #     ]

    def _event_predicate_body(self, feature_structure: FeatureStructure) -> list:
        bodies = []
        raw_category = feature_structure['category'].replace(
            'IntentionalDamaging',
            'Damaging',
        )  # https://knaw-huc.slack.com/archives/D02N1PWJB52/p1788856386706469
        if not raw_category:
            logger.warning(
                f"no category for {feature_structure} in {self.document_id}.xmi",
            )
        elif raw_category == "None":
            pass
        elif raw_category not in self.event_mapping:
            logger.warning(
                f"unknown category {raw_category} for {feature_structure} in "
                f"{self.document_id}.xmi, skipping",
            )
        else:
            mapping = self.event_mapping[raw_category]
            body_id = (f"{uf.URI_BASE_PATTERN}annotations:events:"
                       f"{self.document_id}#event:{feature_structure.xmiID:06d}")
            bodies.append({
                "id": body_id,
                "type": mapping["type"],
                "_label": feature_structure.get_covered_text(),
                "classified_as": mapping["classified_as"],
            })
        return bodies

    # @staticmethod
    # def _event_predicate_body0(feature_structure: FeatureStructure) -> list:
    #     # ic(feature_structure)
    #     bodies = []
    #     raw_category = feature_structure['category']
    #     if not raw_category:
    #         logger.warning(f"no category for {feature_structure}")
    #     else:
    #         category = raw_category.replace("+", "Plus").replace("-", "Min")
    #         category_source = f"{wiki_base}{category}"
    #         bodies.append(
    #             {
    #                 "purpose": "classifying",
    #                 "source": category_source
    #             }
    #         )
    #         relation_type = f"{wiki_base}{feature_structure['relationtype']}"
    #         bodies.append({
    #             "purpose": "classifying",
    #             "source": relation_type
    #         })
    #     return bodies

    @staticmethod
    def _event_argument_body() -> dict[str, str]:
        return {
            "purpose": "classifying",
            "source": uf.event_url("EventArgument"),
        }

    def _as_event_link_web_annotation(
        self,
        argument_identifier: str,
        event_annotation_uri: str,
        argument_annotation_uri: str,
    ) -> dict[str, Any]:
        body_source = argument_identifier
        target1_num = event_annotation_uri.split(':')[-1]
        target2_num = argument_annotation_uri.split(':')[-1]
        return {
            "@context": "http://www.w3.org/ns/anno.jsonld",
            "id": self._annotation_id(
                f"{target1_num}-{target2_num}",
                uf.AnnotationPageType.EVENTS,
            ),
            "type": "Annotation",
            "generated": datetime.today().isoformat(),
            "generator": self.creator_factory.generator(),
            "motivation": "linking",
            "body": {
                "purpose": "classifying",
                "source": body_source,
            },
            "target": [event_annotation_uri, argument_annotation_uri],
        }

    @staticmethod
    def _image_targets(iiif_base_uri: str, xywh_list: list[str]) -> list:
        return [
            {
                "type": "DigitalObject",
                "id": f"{iiif_base_uri}/{xywh}/max/0/default.jpg",
            }
            for xywh in xywh_list
        ]

    def _image_selector_target(self, iiif_base_uri: str, xywh_list: list[str]) -> dict[
        str,
        Any,
    ]:
        selectors = self._fragment_selectors(xywh_list)
        return {
            "type": "SpecificResource",
            "source": {
                "type": ["Image", "DigitalObject"],
                "id": f"{iiif_base_uri}/full/max/0/default.jpg",
            },
            "selector": selectors,
        }

    def _canvas_target(
        self,
        canvas_source: str,
        xywh_list: list[str],
        manifest_uri: str,
    ) -> dict[str, str | dict[str, str | dict[str, str]] | list]:
        selectors = self._fragment_selectors(xywh_list)
        return {
            "type": "SpecificResource",
            "source": {
                '@context': "http://iiif.io/api/presentation/3/context.json",
                "id": canvas_source,
                "type": "Canvas",
                "partOf": {
                    "id": manifest_uri,
                    "type": "Manifest",
                },
            },
            "selector": selectors,
        }

    @staticmethod
    def _fragment_selectors(xywh_list) -> list:
        selectors = []
        for xywh in xywh_list:
            selectors.append({
                "type": "FragmentSelector",
                "conformsTo": "http://www.w3.org/TR/media-frags/",
                "value": f"xywh={xywh}",
            })
        if len(selectors) == 1:
            return selectors[0]
        else:
            return selectors

    @staticmethod
    def _to_xywh(coords: list[Tuple[int, int]]) -> str:
        min_x = min([p[0] for p in coords])
        min_y = min([p[1] for p in coords])
        max_x = max([p[0] for p in coords])
        max_y = max([p[1] for p in coords])
        w = max_x - min_x
        h = max_y - min_y
        return f"{min_x},{min_y},{w},{h}"

    @staticmethod
    def _to_coords(x: int, y: int, w: int, h: int) -> list[Tuple[int, int]]:
        # x, y, w, h = [int(p) for p in xywh.split(',')]
        return [
            (x, y),
            (x + w, y),
            (x + w, y + h),
            (x, y + h),
        ]

    def _svg_selector(
        self,
        coords_list: list = None,
        xywh_list: list[str] = None,
    ) -> str:
        path_defs = []
        height = 0
        width = 0
        if coords_list:
            for coords in coords_list:
                height = max(height, max([c[1] for c in coords]))
                width = max(width, max([c[0] for c in coords]))
                path_def = ' '.join([f"L{c[0]} {c[1]}" for c in coords]) + " Z"
                path_def = 'M' + path_def[1:]
                path_defs.append(path_def)
        else:
            for xywh in xywh_list:
                x, y, w, h = [int(p) for p in xywh.split(",")]
                coords = self._to_coords(x, y, w, h)
                height = max(height, h)
                width = max(width, w)
                path_def = ' '.join([f"L{c[0]} {c[1]}" for c in coords]) + " Z"
                path_def = 'M' + path_def[1:]
                path_defs.append(path_def)
        path = f"""<path d="{' '.join(path_defs)}"/>"""
        return f"""<svg height="{height}" width="{width}">{path}</svg>"""

    def _entity_inference_annotation(self, entity_annotation, entity_type: str) -> dict[
        str,
        Any,
    ]:
        raw_entity_name = entity_annotation["target"][0]['selector'][0]['exact']
        start = entity_annotation["target"][0]['selector'][1]['start']
        end = entity_annotation["target"][0]['selector'][1]['end']
        normalized_entity_name = re.sub(
            r"[^a-z0-9]+",
            "_",
            raw_entity_name.lower(),
        ).strip("_")
        entity_annotation_id = entity_annotation['id']
        annotation_id = self._annotation_id(
            uuid.uuid4(),
            uf.AnnotationPageType.ENTITIES,
        )
        entity_id = self._entity_id(start, end, normalized_entity_name)
        return {
            "@context": [
                "http://www.w3.org/ns/anno.jsonld",
                {
                    "prov": "http://www.w3.org/ns/prov#",
                    "wasDerivedFrom": {
                        "@id": "prov:wasDerivedFrom",
                        "@type": "@id",
                    },
                },
            ],
            "id": annotation_id,
            "type": "Annotation",
            "body": {
                "id": entity_id,
                "type": entity_type,
                "wasDerivedFrom": entity_annotation_id,
                "label": raw_entity_name,
            },
            "target": entity_annotation_id,
        }

    def _event_inference_annotation(
        self, event_annotation: FeatureStructure,
        event_predicate_annotation,
        event_argument_annotation_ids=None,
        event_linking_annotation_ids=None,
    ) -> dict:
        if event_linking_annotation_ids is None:
            event_linking_annotation_ids = []
        if event_argument_annotation_ids is None:
            event_argument_annotation_ids = []
        annotation_id = self._annotation_id(uuid.uuid4(), uf.AnnotationPageType.EVENTS)
        raw_event_name = event_predicate_annotation["target"][0]['selector'][0]['exact']
        normalized_event_name = re.sub(
            r"[^a-z0-9]+",
            "_",
            raw_event_name.lower(),
        ).strip("_")
        event_id = self._event_id(f"{normalized_event_name}:{event_annotation.xmiID}")

        event_type = event_predicate_annotation['body'][0]['source']
        event_annotation_id = event_predicate_annotation['id']
        event_sources = [event_annotation_id]
        event_sources.extend(event_argument_annotation_ids)
        event_sources.extend(event_linking_annotation_ids)
        web_anno = {
            "@context": [
                "http://www.w3.org/ns/anno.jsonld",
                {
                    "prov": "http://www.w3.org/ns/prov#",
                    "glob": uf.event_url(""),
                    "sem": "http://semanticweb.cs.vu.nl/2009/11/sem/",
                    "hasActor": "sem:hasActor",
                    "hasTime": "sem:hasTime",
                    "hasPlace": "sem:hasPlace",
                    "Event": "sem:Event",
                    "roleType": {
                        "@id": "sem:roleType",
                        "@type": "@id",
                    },
                    # "value": {
                    #     "@id": "rdf:value",
                    #     "@type": "@id"
                    # },
                    "wasDerivedFrom": {
                        "@id": "prov:wasDerivedFrom",
                        "@type": "@id",
                    },
                },
            ],
            "id": annotation_id,
            "type": "Annotation",
            "body": {
                "id": event_id,
                "type": ["Event", event_type],
                "wasDerivedFrom": event_sources,
            },
            "target": event_annotation_id,
        }
        actor_args = []
        place_args = []
        time_args = []
        # ic(event_annotation)
        if event_annotation.arguments:
            for arg in event_annotation.arguments.elements:
                # ic(arg, arg.target)
                roleType = f"glob:{arg.role}"
                start = arg.target.begin
                end = arg.target.end
                entity_id = self._event_argument_id(
                    start,
                    end,
                    self.event_argument_entity_dict[arg.xmiID],
                )
                entity_label = arg.target.get_covered_text()
                role = {
                    "type": "sem:Role",
                    "roleType": roleType,
                    "value": {
                        "id": entity_id,
                        "label": entity_label,
                    },
                }
                if arg.role in time_roles:
                    time_args.append(role)
                elif arg.role in place_roles:
                    place_args.append(role)
                else:
                    actor_args.append(role)
        if actor_args:
            web_anno['body']['hasActor'] = actor_args
        if place_args:
            web_anno['body']['hasPlace'] = place_args
        if time_args:
            web_anno['body']['hasTime'] = time_args
        return web_anno

    def _annotation_id(self, extra_id: object, ap_type: uf.AnnotationPageType) -> str:
        return uf.annotation_url(ap_type, self.document_id, str(extra_id))
        # return f"urn:example:globalise:annotation:{self.document_id}:{extra_id}"

    @staticmethod
    def _event_id(extra_id: object) -> str:
        return uf.event_url(str(extra_id))
        # return f"urn:example:globalise:event:{self.document_id}:{extra_id}"

    def _entity_id(self, start: int, end: int, normalized_label: str) -> str:
        return (f"{uf.URI_BASE_PATTERN}entity:{self.document_id}:{start}-{end}:"
                f"{normalized_label}")

    def _event_argument_id(self, start: int, end: int, normalized_label: str) -> str:
        return (f"{uf.URI_BASE_PATTERN}event_argument:{self.document_id}:{start}-"
                f"{end}:{normalized_label}")

    def _new_id(self, id_type: str) -> str:
        base = uf.annotation_page_url(uf.AnnotationPageType.ENTITIES, self.document_id)
        return f"{base}#{id_type.lower()}:{self._next_id_number():06d}"

    @staticmethod
    def _next_id_number() -> int:
        num = id_counter.value
        id_counter.value += 1
        return num

    @staticmethod
    def _load_word_offsets(offsets_path: str) -> dict[str, Offset]:
        log_reading_file(offsets_path)
        with open(offsets_path, 'rb') as f:
            items = orjson.loads(f.read()).items()
        return {k: Offset(v['begin'], v['end']) for k, v in items}


class XMIProcessorFactory:

    def __init__(
        self,
        typesystem_path: str,
        timespan4inventory: dict[str, dict[str, str]],
        event_mapping: dict[str, Any],
        git_commit_id: Optional[str] = None,
    ) -> None:
        log_reading_file(typesystem_path)
        with open(typesystem_path, 'rb') as f:
            self.typesystem = cas.load_typesystem(f)
        self.document_data = self._read_document_data()
        if git_commit_id:
            self.commit_id = git_commit_id
        else:
            self.commit_id = git.read_current_commit_id(
                warn_on_uncommitted_changes=True,
            )
        self.timespan4inventory = timespan4inventory
        self.event_mapping = event_mapping
        self.errors = []

    def get_xmi_processor(
        self, xmi_path: str, htr_offset: dict[str, Offset],
        presentation_version: int = 2,
    ) -> XMIProcessor:
        inv_nr = xmi_path.split('/')[1]
        timespan = self._time_span(inv_nr)
        return XMIProcessor(
            typesystem=self.typesystem,
            document_data=self.document_data,
            commit_id=self.commit_id,
            xmi_path=xmi_path,
            htr_offset=htr_offset,
            event_mapping=self.event_mapping,
            time_span=timespan,
            presentation_version=presentation_version,
        )

    @cache
    def _time_span(self, inv_nr: str) -> dict[str, str]:
        ts = self.timespan4inventory.get(inv_nr, {})
        if ts:
            return {
                "type": "TimeSpan",
                "end_of_the_begin": ts["end_of_the_begin"],
                "begin_of_the_end": ts["begin_of_the_end"],
            }
        else:
            self.errors.append(f"no timespan found for inv.nr. {inv_nr}")
            return {"type": "TimeSpan"}

    @staticmethod
    def _read_document_data() -> dict[str, object]:
        path = "data/document_data.json"
        log_reading_file(path)
        with open(path) as f:
            return orjson.loads(f.read())


from argparse import Namespace


@logger.catch(reraise=True)
def get_arguments() -> Namespace:
    parser = argparse.ArgumentParser(
        description="Extract NER Web Annotations from XMI files",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "-v",
        help="Turn on logging",
        action="store_true",
        default=False,
        dest='verbose',
    )
    parser.add_argument(
        "-x",
        "--xmi-dir",
        help="The directory containing the xmi files, grouped by inventory number",
        type=str,
        required=True,
    )
    parser.add_argument(
        "-p",
        "--pagexml-dir",
        help="The directory containing the pagexml files, grouped by inventory number",
        type=str,
        required=True,
    )
    parser.add_argument(
        "-w",
        "--word-offsets-dir",
        help="The directory containing the word offset files, one per page",
        type=str,
        required=True,
    )
    parser.add_argument(
        "-m",
        "--manifests-dir",
        help="The directory containing the manifest files, one per inventory number",
        type=str,
        required=True,
    )
    parser.add_argument(
        "-t",
        "--type-system",
        help="The TypeSystem.xml to use",
        type=str,
        required=True,
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        help="The directory to write the output files in",
        type=str,
    )
    parser.add_argument(
        "--git-commit",
        help="The git commit to use for the provenance (will be calculated if omitted)",
        type=str,
    )
    parser.add_argument(
        "-i",
        "--inv-nr",
        help="Process only files from this inventory number",
        type=str,
    )
    return parser.parse_args()


# def extract_web_annotations(xmi_paths: list[str], typesystem_path: str, output_dir:
# str):
#     if not output_dir:
#         output_dir = "."
#     xpf = XMIProcessorFactory(typesystem_path)
#     for xmi_path in xmi_paths:
#         basename = xmi_path.split('/')[-1].replace('.xmi', '').replace(' ', "_")
#         xp = xpf.get_xmi_processor(xmi_path)
#
#         txt_path = f"{output_dir}/{basename}_plain-text.txt"
#         log_writing_file(txt_path}")
#         with open(txt_path, 'w') as f:
#             f.write(xp.text)
#
#         nea = xp.get_named_entity_annotations()
#         entity_ids = [a['body']['id'] for a in nea if 'id' in a['body']]
#         eva = xp.get_event_annotations(entity_ids)
#         json_path = f"{output_dir}/{basename}_web-annotations.json"
#         all_web_annotations = (nea + eva)
#         log_writing_file(json_path}")
#         with open(json_path, 'w') as f:
#             json.dump(all_web_annotations, f, indent=2, ensure_ascii=False)


def export_ner_annotations(ner_annotations: list, out_path: str) -> None:
    log_writing_file(out_path)
    # ic(ner_annotations[456])
    with open(out_path, 'wb') as f:
        f.write(orjson.dumps(ner_annotations))


# def export_annotation_list(annotations: list[dict[str, object]], out_path: str,
# presentation_version: int = 2) -> None:
#     list_id = out_path.replace("out/", f"{MANIFEST_BASE_URL}/")
#     anno_list = {
#         "@context": f"http://iiif.io/api/presentation/{
#         presentation_version}/context.json"
#     }
#     if presentation_version == 2:
#         anno_list["@id"] = list_id
#         anno_list["@type"] = "sc:AnnotationList"
#         anno_list["resources"] = annotations
#     elif presentation_version == 3:
#         anno_list["id"] = list_id
#         anno_list["type"] = "AnnotationPage"
#         anno_list["items"] = annotations
#     else:
#         raise Exception(f"presentation_version {presentation_version} unknown")
#
#     # log_writing_file(out_path}")
#     with open(out_path, 'w') as f:
#         json.dump(anno_list, fp=f, indent=4, ensure_ascii=False)


def export_text(page_texts: list[str], out_path: str) -> None:
    log_writing_file(out_path)
    with open(out_path, 'w') as f:
        f.write("\n".join(page_texts))


NUMBERS = re.compile("[0-9]+")
NO_NUMBERS = re.compile("[^0-9]+")


def number_part(path: str) -> tuple[int, str]:
    last = path.split("/")[-1]
    num_part = re.sub(pattern=NO_NUMBERS, string=last, repl="")
    other_part = re.sub(pattern=NUMBERS, string=last, repl="")
    return int(num_part), other_part


@dataclass
class InventoryProcessingContext:
    xmi_dir: str
    output_dir: str
    pagexml_dir: str
    xpf: XMIProcessorFactory
    presentation_version: int
    manifests_dir: str


# def load_processed_inventories() -> list[str]:
#     path = "out/processed_ner_inv.json"
#     if os.path.exists(path):
#         log_reading_file(path}")
#         with open(path) as f:
#             return json.load(f)
#     return []


# def store_processed_inventories(processed_inventories: list[str]) -> None:
#     path = "out/processed_ner_inv.json"
#     log_writing_file(path}")
#     with open(path, "w") as f:
#         json.dump(processed_inventories, fp=f, ensure_ascii=False)


def extract_ner_web_annotations(
    pagexml_dir: str,
    xmi_dir: str,
    manifests_dir: str,
    word_offsets_dir: str,
    type_system_path: str,
    output_dir: str,
    inv_nr: str = None,
    git_commit: str = None,
) -> None:
    timespan4inventory = load_timespan_dict()
    xmi_dirs = sorted(glob.glob(f"{xmi_dir}/[0-9]*"), key=inv_nr_sort_key)
    if inv_nr is not None:
        xmi_dirs = [x for x in xmi_dirs if x.endswith(f"/{inv_nr}")]

    xpf = XMIProcessorFactory(
        typesystem_path=type_system_path, timespan4inventory=timespan4inventory,
        git_commit_id=git_commit,
    )

    total.value = len(xmi_dirs)
    logger.info(f"{total.value} inventories to process...")
    run_in_parallel(output_dir, pagexml_dir, xmi_dirs, xpf, manifests_dir)
    # run_sequentially(output_dir, pagexml_dir, plain_text_file_type, trc, xmi_dirs,
    # xpf)
    logger.info("done!")


def load_timespan_dict() -> dict[str, dict[str, str]]:
    path = "data/inventory2timespan.json"
    log_reading_file(path)
    with open(path) as f:
        return orjson.loads(f.read())


def run_in_parallel(
    output_dir: str,
    pagexml_dir: str,
    xmi_dirs: list[str],
    xpf: XMIProcessorFactory,
    manifests_dir: str,
) -> None:
    contexts = [
        InventoryProcessingContext(
            xmi_dir=xmi_dir,
            output_dir=output_dir,
            pagexml_dir=pagexml_dir,
            xpf=xpf,
            presentation_version=PRESENTATION_VERSION,
            manifests_dir=manifests_dir,
        )
        for xmi_dir in xmi_dirs
    ]
    with mp.Pool(5) as p:
        results = p.map(func=process_inventory, iterable=contexts)
    for result in results:
        logger.info(f"finished {result}")
    # with ThreadPoolExecutor() as executor:
    #     results = executor.map(process_inventory, contexts)
    #     for result in results:
    #         logger.info(f"finished {result}")


def run_sequentially(
    output_dir,
    pagexml_dir,
    xmi_dirs,
    xpf,
    manifests_dir: str,
) -> None:
    start_time.value = time.perf_counter()
    for xmi_dir in xmi_dirs:
        context = InventoryProcessingContext(
            xmi_dir=xmi_dir,
            output_dir=output_dir,
            pagexml_dir=pagexml_dir,
            xpf=xpf,
            presentation_version=PRESENTATION_VERSION,
            manifests_dir=manifests_dir,
        )
        process_inventory(context)
        # show_progress(None)


def process_inventory(context: InventoryProcessingContext):
    tic = time.perf_counter()
    xmi_dir = context.xmi_dir
    export_dir = context.output_dir
    pagexml_dir = context.pagexml_dir
    xpf = context.xpf

    inv_nr = xmi_dir.split('/')[-1]
    out_dir = f"{export_dir}/{inv_nr}"
    new_manifest_path = f"{out_dir}/{inv_nr}.json"
    if False and os.path.isfile(new_manifest_path):
        logger.info(f"annotated manifest {new_manifest_path} found, skipping {xmi_dir}")
    else:
        logger.info(f"processing {xmi_dir}...")

        xmi_paths = sorted(glob.glob(f"{xmi_dir}/*.xmi"))

        os.makedirs(f"{out_dir}/normalized-word-offsets", exist_ok=True)
        anno_out_path = f"{out_dir}/ner-annotations.json"
        # ttl_out_path = f"{out_dir}/ner-annotations.ttl"
        text_out_path = f"{out_dir}/text.txt"
        ner_annotations = []
        page_texts = []
        manifest = load_manifest(context.manifests_dir, inv_nr)
        manifest_item_idx, iiif_base_uri_idx, canvas_id_idx = index_manifest_items(
            manifest,
        )
        htr_offset = None
        for xmi_path in xmi_paths:
            pagexml_path = get_page_xml_path(xmi_path, pagexml_dir)
            plain_text_source = handle_page_xml(
                xmi_path,
                pagexml_path,
                xpf,
                iiif_base_uri_idx,
                canvas_id_idx,
            )
            ner_annotations, event_annotations, normalized_text, normalized_offset = (
                handle_xmi(
                    xmi_path=xmi_path,
                    ner_annotations=ner_annotations,
                    xpf=xpf,
                    plain_text_source=plain_text_source,
                    manifest=manifest,
                    manifest_item_idx=manifest_item_idx,
                    htr_offset=htr_offset,
                    presentation_version=context.presentation_version,
                )
            )
        manifest['id'] = f"{MANIFEST_BASE_URL}/{inv_nr}/{inv_nr}.json"
        store_manifest(inv_nr, manifest, export_dir)

        export_ner_annotations(ner_annotations, anno_out_path)
        # export_in_ttl(ner_annotations, anno_out_path)
        export_text(page_texts, text_out_path)
        toc = time.perf_counter()
        logger.info(
            f"processed all xmi files from {xmi_dir} in {toc - tic:0.2f} seconds",
        )
    show_progress(None)
    return xmi_dir


def _iiif_base_uri(canvas_item: dict[str, Any]) -> str:
    first_service = canvas_item['items'][0]['items'][0]['body']['service'][0]
    if "@id" in first_service:
        return first_service['@id']
    elif "id" in first_service:
        return first_service['id']
    else:
        logger.error(f"no @id or id found in item.items[0].items[0].body.service[0]")
        return None


def _page_id(canvas_item: dict[str, Any]) -> str:
    return canvas_item["label"]["en"][0].split(" ")[0]


def index_manifest_items(manifest: dict[str, Any]) -> tuple[
    dict[str, int],
    dict[str, str],
    dict[str, str],
]:
    manifest_item_idx = {_page_id(item): i for i, item in enumerate(manifest["items"])}
    iiif_base_uri_idx = {_page_id(item): _iiif_base_uri(item) for item in
        manifest["items"]}
    canvas_id_idx = {_page_id(item): item['id'] for item in manifest["items"]}
    return manifest_item_idx, iiif_base_uri_idx, canvas_id_idx


def load_manifest(manifests_dir: str, inv_nr: str) -> dict[str, object]:
    manifest_path = f"{manifests_dir}/{inv_nr}.json"
    log_reading_file(manifest_path)
    with open(manifest_path) as f:
        manifest = orjson.loads(f.read())
    return manifest


def store_manifest(inv_nr: str, manifest: dict[str, object], out_dir: str) -> None:
    manifest_path = f"{out_dir}/{inv_nr}/{inv_nr}.json"
    log_writing_file(manifest_path)
    with open(manifest_path, 'wb') as f:
        f.write(orjson.dumps(manifest))


def handle_xmi(
    xmi_path: str,
    ner_annotations: list,
    event_annotations: list,
    xpf: XMIProcessorFactory,
    plain_text_source: str,
    manifest: dict[str, object],
    manifest_item_idx: dict[str, int],
    htr_offset: dict[str, Offset],
    presentation_version: int = 2,
) -> tuple[list[Any], list[Any], str, dict[Any, Any]]:
    xp = xpf.get_xmi_processor(
        xmi_path=xmi_path,
        presentation_version=presentation_version,
        htr_offset=htr_offset,
    )
    page_text = xp.text
    basename = get_base_name(xmi_path)

    # text_path = f"{out_dir}/{basename}.txt"
    # # log_writing_file(text_path}")
    # with open(text_path, 'w') as f:
    #     f.write(page_text)

    basename_parts = basename.split("_")
    xp.plain_text_source = plain_text_source
    xp.document_id = basename
    nea = xp.get_named_entity_annotations()
    ner_annotations.extend(nea)
    ea = xp.get_event_annotations()
    event_annotations.extend(ea)

    # normalized_word_offsets_path = f"{out_dir}/normalized-word-offsets/{
    # basename}.json"
    # xp.store_normalized_word_offsets(normalized_word_offsets_path)

    # entity_ids = [a['body']['id'] for a in nea if 'id' in a['body']]
    # eva = xp.get_event_annotations(entity_ids)
    # ner_annotations.extend(eva)
    inv_nr = basename_parts[-2]
    # annotation_list_path = f"out/{inv_nr}/iiif-annotations-{basename}.json"
    # export_annotation_list(annotations=xp.get_iiif_annotations(),
    # out_path=annotation_list_path,
    #                        presentation_version=presentation_version)
    manifest_items = manifest["items"]
    if basename in manifest_item_idx:
        relevant_item_index = manifest_item_idx[basename]
        manifest_items[relevant_item_index]["annotations"] = [
            {
                "@context": f"http://iiif.io/api/presentation/"
                            f"{presentation_version}/context.json",
                "id": f"{MANIFEST_BASE_URL}/{inv_nr}/iiif-annotations-{basename}.json",
                "type": "AnnotationPage",
            },
        ]
    else:
        logger.warning(
            f"no canvas entry found in manifest {inv_nr}.json for {basename}",
        )
    return ner_annotations, event_annotations, page_text, xp.normalized_word_offset


def get_base_name(path: str):
    return path.split("/")[-1].replace(".xmi", "")


# def make_transcription_annotation_page(page_xml_path) -> None:
#     pass


def handle_page_xml(
    xmi_path: str,
    page_xml_path: str,
    xpf: XMIProcessorFactory,
    iiif_base_uri_for_base_name: dict[str, str],
    canvas_id_for_base_name: dict[str, str],
) -> str:
    base_name = get_base_name(xmi_path)
    # page_xml_path = get_page_xml_path(xmi_path, pagexml_dir)
    # make_transcription_annotation_page(page_xml_path)
    scan_doc = px.parse_pagexml_file(pagexml_file=page_xml_path)
    if base_name in iiif_base_uri_for_base_name:
        iiif_base_uri = iiif_base_uri_for_base_name[base_name]
        canvas_id = canvas_id_for_base_name[base_name]
    else:
        logger.warning(f"base_name {base_name} not found in manifest")
        iiif_base_uri = f"http://canvas-{base_name}-not-found-in-manifest"
        canvas_id = f"http://canvas-{base_name}-not-found-in-manifest"
    text, marginalia_ranges, header_range, paragraph_ranges, word_interval_tree = (
        gt.extract_paragraph_text(
            scan_doc,
            iiif_base_uri=iiif_base_uri,
            canvas_id=canvas_id,
        )
    )

    plain_text = text
    plain_text_source = (
        f"{uf.URI_BASE_PATTERN}annotations:transcriptions:{base_name}#page-normalized"
    )

    md5 = hashlib.md5(plain_text.encode()).hexdigest()
    xpf.document_data[base_name] = {
        "plain_text_source": plain_text_source,
        "plain_text_md5": md5,
        "text_intervals": list(word_interval_tree),
    }
    return plain_text_source


def get_page_xml_path(xmi_path: str, pagexml_dir: str) -> str:
    path_parts = xmi_path.split('/')
    xmi_base = path_parts[-1].replace('.xmi', '')
    inv_nr = path_parts[-2]
    return f"{pagexml_dir}/{inv_nr}/{xmi_base}.xml"


@logger.catch(reraise=True)
def main() -> None:
    args = get_arguments()
    logger.remove()
    if args.verbose:
        # make loguru logger work with tqdm
        logger.add(lambda msg: tqdm.write(msg, end=""), colorize=True)
    else:
        logger.add(sink=sys.stderr, level="WARNING")

    if args.xmi_dir:
        extract_ner_web_annotations(
            pagexml_dir=args.pagexml_dir,
            xmi_dir=args.xmi_dir,
            manifests_dir=args.manifests_dir,
            word_offsets_dir=args.word_offsets_dir,
            type_system_path=args.type_system,
            output_dir=args.output_dir,
            inv_nr=args.inv_nr,
            git_commit=args.git_commit,
        )


if __name__ == '__main__':
    main()
