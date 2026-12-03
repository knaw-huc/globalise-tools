.PHONY: all
all: help

.SECONDARY:
.DELETE_ON_ERROR:

SHELL := /bin/bash

RED    := \033[1;31m
GREEN  := \033[1;32m
YELLOW := \033[1;33m
BLUE   := \033[1;34m
RESET  := \033[0m

pagexml_directory := ~/c/data/globalise/pagexml
xmi_directory     := ~/c/data/globalise/ner

TODAY     := $(shell date +"%Y-%m-%d")
TODAY_TAG := $(shell date +"%Y.%m.%d")

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: FORCE
FORCE:

require = @test -e $(1) || { echo "❌ missing: $(1)"; exit 1; }

#-----------------------------------------------------------------------------------------------------------------------

.make/ data/:
	@mkdir -p $@

.make/1.04.02.etag: FORCE # phony file for EAD XML work/1.04.02.xml
	@mkdir -p .make data
	curl -s \
		--etag-save .make/1.04.02.etag.tmp \
		--etag-compare .make/1.04.02.etag \
		-o work/1.04.02.xml.tmp \
		https://www.nationaalarchief.nl/onderzoeken/archief/1.04.02/download/xml
	@if [ -f work/1.04.02.xml.tmp ]; then \
		mv work/1.04.02.xml.tmp data/1.04.02.xml; \
	fi
	@mv .make/1.04.02.etag.tmp .make/1.04.02.etag

.make/pagexml-%: | .make/
	@mkdir -p work/pagexml
	scp globalise-vm:/data/globalise-data/annotation-lists/data/pagexml/$*.zip work/pagexml/ && unzip -o --qq -j work/pagexml/$*.zip -d work/pagexml/$*/
	@touch $@

data/1.04.02.xml: #.make/1.04.02.etag | work/
	@:

data/all-page-ids.lst data/NL-HaNA_1.04.02_mets.csv: | data/
	$(call require, $@)

data/inventory2dates.json: | data/
	@echo -e "$(RED)Contact Leon van Wissen for $@ ('a mapping between inventory number and date')$(RESET)"
	@exit 1

work/document_metadata.csv: | work
	wget https://raw.githubusercontent.com/globalise-huygens/annotation/main/2023/documents/document_metadata.csv?token=GHSAT0AAAAAAB5IWT2N2Q3F56VQALTYBSDQZHPKMAA --output-document $@

work/generale_missiven.csv: | work
	wget https://datasets.iisg.amsterdam/api/access/datafile/10784 --output-document $@

work/globalise-inventories.json: data/inventory2dates.json data/all-page-ids.lst data/1.04.02.xml scripts/gt_make_globalise_documents_file.py
	poetry run gt-make-globalise-documents-file

work/iiif-url-mapping.csv: scripts/gt_map_pagexml_to_iiif_url.py data/NL-HaNA_1.04.02_mets.csv | data/
	poetry run gt-map-pagexml-to-iiif-url --data-dir data

work/inventory2timespan.json: data/inventory2dates.json scripts/gt_convert_inventory_dates.py poetry_scripts.py
	poetry run gt-convert-inventory-dates
	poetry run gt-validate-inventory-timespan-completeness

work/pagexml_map.json: scripts/gt_create_pagexml_map.py data/external_ids.csv
	poetry run gt-create-pagexml-map

work/scan_url_mapping.json: scripts/gt_extract_scan_url_mapping.py | data/
	poetry run gt-extract-scan-url-mapping

work/%/transcriptions:
	scp globalise-vm:/data/globalise-data/annotation-lists/work/annotation-lists/$*-annotation-lists.zip .
	cd work && mkdir -p $* && cd $* && unzip -oq ../../$*-annotation-lists.zip && rm ../../$*-annotation-lists.zip

work/%/document.txt work/%/index.json: work/documents-per-inventory.json data/placename-alternatives.json work/globalise-inventories.json work/%/entity_hierarchy.json work/%/annotation_enhancements.json scripts/gt_make_inventory_index.py | work/%/transcriptions
	poetry run gt-make-inventory-index -d work/documents-per-inventory.json -p data/placename-alternatives.json $*

#work/%/entity_hierarchy.json:
#	@mkdir -p work/$*
#	cp ../globalise-ktools/work/$*/entity_hierarchy.json $@

#work/%/annotation_enhancements.json:
#	@mkdir -p work/$*
#	cp ../globalise-ktools/work/$*/annotation_enhancements.json $@

work/%/xmi: data/xmi/%.zip
	current=$(shell pwd) && (cd work/ && unzip -oq $$current/data/xmi/$*.zip)
	mkdir -p work/$*/xmi
	mv work/$*/*.xmi work/$*/xmi/

.PHONY: extract-all
extract-all:
	poetry run gt-extract-text --iiif-mapping-file work/iiif-url-mapping.csv data/[0-9]* && mv *.{txt,json,conll} out/

.PHONY: sample
sample:
	poetry run gt-select-annotations > out/sample.json

.PHONY: install-spacy-model
install-spacy-model:
	poetry run python -m spacy download nl_core_news_lg

.PHONY: web-annotations
web-annotations:
	poetry run gt-convert-webanno-tsv-to-web-annotations > out/entity-annotations.json

.PHONY: test-untangle
test-untangle: work/iiif-url-mapping.csv work/pagexml_map.json work/scan_url_mapping.json
	poetry run gt-untangle-globalise -cd conf -cn test.yaml
#	make test-missive-annotations
#	make test-inception-annotations

.PHONY: test-missive-annotations
test-missive-annotations: out/*/web_annotations.json work/generale_missiven.csv work/iiif-url-mapping.csv scripts/gt_create_missive_annotations.py conf/test.yaml
	poetry run gt-create-missive-annotations -cd conf -cn test.yaml

.PHONY: test-inception-annotations
test-inception-annotations: data/2024/document_metadata.csv work/iiif-url-mapping.csv scripts/gt_convert_inception_annotations_2024.py conf/test.yaml
	poetry run gt-convert-inception-annotations-2024 -cd conf -cn test.yaml

.PHONY: test-xmi-generation
test-xmi-generation: data/2024/document_metadata.csv scripts/gt_import_document.py conf/test.yaml
	poetry run gt-import-document -cd conf -cn test.yaml

.PHONY: prod-xmi-generation
prod-xmi-generation: data/2024/document_metadata.csv scripts/gt_import_document.py conf/prod.yaml
	poetry run gt-import-document -cd conf -cn prod.yaml

.PHONY: convert-example-xmi
convert-example-xmi: scripts/gt-convert-example-xmi.sh
	scripts/gt-convert-example-xmi.sh

.PHONY: fix-reading-order
fix-reading-order:
	poetry run gt-fix-reading-order -i ~/e/globalise/pagexml/2023-09/1.04.02 -o out-local/fixed-pagexml -m work/document_metadata.csv -m data/document_metadata_esta.csv | tee > out-local/fix-reading-order.log

.PHONY: extract-paragraph-text
extract-paragraph-text:
	poetry run gt-extract-paragraph-text -i ~/e/globalise/pagexml/2023-09/1.04.02 -o out-local | tee > out-local/extract-paragraph-text.log

.PHONY: install
install:
	poetry update
	poetry install

.PHONY: watch-mongodb-data-space
watch-mongodb-data-space:
	kubectl exec -it $(shell kubectl get pods -o custom-columns=POD_ID:.metadata.name -l app=globalise-annorepo-mongodb --no-headers) -- watch -n 60 -d df -h /data/db

.PHONY: refresh-manifests
refresh-manifests:
	s5cmd cp "s3://globalise-data/objects/inventory/*.manifest.json" data/manifests/ > /dev/null
	cd data/manifests && for m in *.manifest.json; do mv $$m $${m/.manifest/}.gz && gunzip --force $${m/.manifest/}.gz; done

.PHONY: process-manifests
process-manifests:
	poetry run gt-process-manifests

.PHONY: test-paragraph-extraction
test-paragraph-extraction:
	poetry run gt-extract-paragraph-text

.PHONY: run-provenance
run-provenance:
	cd ~/workspaces/provenance/provenance-server && make run-server

#-----------------------------------------------------------------------------------------------------------------------

#.PHONY: process-ner-xmi
#process-ner-xmi: scripts/gt_ner_xmi_to_wa.py $(pagexml_directory) $(xmi_directory) data/typesystem.xml
#	@if [[ -z "${TEXTREPO_API_KEY}" ]]; then echo -e "$(RED)ENV variable TEXTREPO_API_KEY not set, set and retry$(RESET)" && exit 1 ; fi
#	poetry run gt-ner-xmi-to-wa \
#		--pagexml-dir ~/c/data/globalise/pagexml \
#		--xmi-dir ~/c/data/globalise/ner \
#		--type-system=data/typesystem.xml \
#		--output-dir=out \
#		--text-repo=https://globalise.tt.di.huc.knaw.nl/textrepo \
#		--api-key=$(TEXTREPO_API_KEY)
#
#out/3598/ner-annotations.json: scripts/gt_ner_xmi_to_wa.py $(wildcard $(pagexml_directory)/3598/*.xml) $(wildcard .local/new/3598/*.xmi) data/typesystem.xml
#	@if [[ -z "${TEXTREPO_API_KEY}" ]]; then echo -e "$(RED)ENV variable TEXTREPO_API_KEY not set, set and retry$(RESET)" && exit 1 ; fi
#	poetry run gt-ner-xmi-to-wa \
#		--pagexml-dir ~/c/data/globalise/pagexml \
#		--xmi-dir .local/new \
#		--type-system=data/typesystem.xml \
#		--output-dir=out \
#		--text-repo=https://globalise.tt.di.huc.knaw.nl/textrepo \
#		--api-key=$(TEXTREPO_API_KEY) \
#		--inv-nr=3598
#
#.PHONY: process-ner-xmi-3598
#process-ner-xmi-3598: out/3598/ner-annotations.json
#	@:

#-----------------------------------------------------------------------------------------------------------------------

# .PHONY: annotation-pages-% # % wildcards and .PHONY don't mix
annotation-pages-%: .make/annotation-pages-%
	@:

# .PHONY: index-json-%
index-json-%: work/%/index.json
	@echo "created/updated $<"

data/manifests/%.json:
	s5cmd cp "s3://globalise-data/objects/inventory/$*.manifest.json" $@.gz
	gunzip $@.gz

.make/annotation-pages-%: work/%/xmi .make/pagexml-% data/manifests/%.json ./scripts/gt-create-annotation-lists-for-inventory-number.sh ./scripts/gt_create_annotation_lists_for_inventory_number.py ./scripts/gt_ner_xmi_to_wa.py data/typesystem.xml data/eventmapping.json | .make
	./scripts/gt-create-annotation-lists-for-inventory-number.sh $*
	ls -lF work/$*
	touch $@

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: run-inception
run-inception:
	cd ~/workspaces/globalise/inception-local/ && docker compose up --detach && open http://localhost:8088/

.PHONY: stop-inception
stop-inception:
	cd ~/workspaces/globalise/inception-local/ && docker-compose down

.PHONY: browse-globalise-inception
browse-globalise-inception:
	open https://text-annotation.huc.knaw.nl/

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: version-update-patch
version-update-patch:
	poetry run version patch

.PHONY: version-update-minor
version-update-minor:
	poetry run version minor

.PHONY: version-update-major
version-update-major:
	poetry run version major

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: detect-copy-paste
detect-copy-paste:
	pmd cpd --minimum-tokens 50 --dir globalise_tools --dir scripts --language python | less

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: docker
docker:
	docker build -t knaw-huc/globalise-tools .

.PHONY: docker-run
docker-run:
	docker run -t -i -v .:/data knaw-huc/globalise-tools

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: clean
clean:
	rm -rf .make

.PHONY: test
test:
	poetry run pytest

.PHONY: repo-tag
repo-tag:
	git tag -a $(TODAY_TAG) -m "$(TODAY)" && git push --tags

#-----------------------------------------------------------------------------------------------------------------------
# # embeddings (experimental, on pause)
#
# .PHONY: generate-embeddings-%
# generate-embeddings-%: .make/generate-embeddings-%
# 	@:
#
# work/%/embeddings:
# 	@mkdir -p $@
#
# .make/generate-embeddings-%: work/%/index.json scripts/gt_generate_embeddings_for_inventory_index.py| .make work/%/embeddings
# 	poetry run gt-generate-embeddings-for-inventory-index --inventory-index-file $< --embeddings-folder work/$*/embeddings
# 	touch $@

#-----------------------------------------------------------------------------------------------------------------------

.PHONY: help
help:
	@echo -e "make-tools for $(GREEN)globalise-tools$(RESET)"
	@echo
	@echo -e "Please use \`$(YELLOW)make <target>$(RESET)', where $(YELLOW)<target>$(RESET) is one of:"
	@echo -e "  $(BLUE)install$(RESET)                    - to install the necessary requirements"
	@echo -e "  $(BLUE)install-spacy-model$(RESET)        - to load the 'nl_core_news_lg' language model used by spacy"
	@echo
	@echo -e "  $(BLUE)test$(RESET)                       - run the tests"
	@echo
	@echo -e "  $(BLUE)repo-tag$(RESET)                   - tag the current state of this git repo with the current date: $(TODAY_TAG)"
	@echo
	@echo -e "  $(BLUE)docker$(RESET)                     - build a docker container containing everything"
	@echo -e "  $(BLUE)docker-run$(RESET)                 - run the docker container interactively (build it first)"
#	@echo -e "  $(BLUE)extract-all$(RESET)            		to extract text and annotations from all document directories"
#	@echo -e "  $(BLUE)web-annotations$(RESET)            - to generate the web-annotations"
	@echo
	@echo -e "  $(BLUE)version-update-patch$(RESET)       - to update the project version to the next patch version"
	@echo -e "  $(BLUE)version-update-minor$(RESET)       - to update the project version to the next minor version"
	@echo -e "  $(BLUE)version-update-major$(RESET)       - to update the project version to the next major version"
	@echo
	@echo -e "  $(BLUE)run-provenance$(RESET)             - to start a local provenance server"
	@echo -e "  $(BLUE)run-inception$(RESET)              - to start a local inception"
	@echo -e "  $(BLUE)stop-inception$(RESET)             - to stop the local inception"
	@echo
	@echo -e "  $(BLUE)browse-globalise-inception$(RESET) - to open the globalise inception in a browser"
	@echo
	@echo -e "  $(BLUE)test-untangle$(RESET)              - to generate and upload segmented text and web-annotations using test settings"
#	@echo -e "  $(BLUE)test-missive-annotations$(RESET)   - to generate general missive web-annotations using test settings"
#	@echo -e "  $(BLUE)test-inception-annotations$(RESET) - to generate document web-annotations from the inception export using test settings"
	@echo -e "  $(BLUE)test-xmi-generation$(RESET)        - to generate xmi using test settings"
	@echo -e "  $(BLUE)prod-xmi-generation$(RESET)        - to generate xmi using prod settings"
	@echo
	@echo -e "  $(BLUE)convert-example-xmi$(RESET)        - to generate web annotations from the example set of xmi files"
	@echo -e "  $(BLUE)fix-reading-order$(RESET)          - to generate pagexml with corrected reading order"
	@echo
	@echo -e "  $(BLUE)test-paragraph-extraction$(RESET)  - to generate logical and physical text segment files"
	@echo -e "  $(BLUE)extract-paragraph-text$(RESET)     - to generate a tsv file with the paragraph text of the pagexml"
	@echo
	@echo -e "  $(BLUE)sample$(RESET)                     - to extract a sample of web annotations where every type is represented"
	@echo -e "  $(BLUE)detect-copy-paste$(RESET)          - find code duplication"
	@echo
#	@echo -e "  $(BLUE)process-ner-xmi$(RESET)            - to generate web annotations from the ner enriched xmi files"
#	@echo
	@echo -e "  $(BLUE)annotation-pages-<inv_nr>$(RESET)  - to generate annotation pages for the given inventory number $(GREEN)inv_nr$(RESET)"
	@echo -e "  $(BLUE)index-json-<inv_nr>$(RESET)        - to generate the file for indexing the documents in inventory number $(GREEN)inv_nr$(RESET)"
	@echo
# 	@echo -e "  $(BLUE)generate-embeddings-<inv_nr>$(RESET) - to generate embeddings per document for the index.json of the given $(GREEN)inv_nr$(RESET) in work/<inv_nr>/embeddings"
