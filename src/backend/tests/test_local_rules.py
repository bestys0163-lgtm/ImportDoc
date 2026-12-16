from app.services.local_rules import classify_page, extract_labels


def test_titles_are_page_specific_and_references_are_not_titles():
    assert classify_page("Packing List\nInvoice No. 0001") == "PACKING_LIST"
    assert classify_page("BILL OF LADING (B/L)") == "TRANSPORT_DOCUMENT"
    assert classify_page("Tờ khai hàng hóa nhập khẩu (thông quan)") == "CUSTOMS_DECLARATION_SCAN"
    assert classify_page("Pursuant to Commercial Invoice No. 0042") is None
    assert classify_page("Commercial Invoice\nPacking List") is None


def test_identifiers_and_dates_keep_their_source_scope():
    text = "Invoice No.: 001-23/4  Date: 18-Aug-2026\nContract No. AB009"
    assert extract_labels(text, "COMMERCIAL_INVOICE") == {
        "doc_number": "001-23/4", "issue_date": "18-Aug-2026", "contract_ref_no": "AB009",
    }
    assert extract_labels("Invoice No. 0001\nInvoice Date: 2026-08-18", "PACKING_LIST") == {
        "invoice_ref_no": "0001", "invoice_ref_date": "2026-08-18",
    }


def test_transport_totals_do_not_mix_with_other_fields():
    text = """B/L NO.: ABCD00000001
    PORT OF DISCHARGE: CAI MEP, VN
    PLACE OF DELIVERY: CAT LAI
    Gross Weight: 2,129.500 KGS
    Total Net Weight: 2,025 KG
    Tổng số kiện: 3 PALLETS
    Total Volume: 12.5 CBM
    Container No.: XYZU0000202
    Seal No.: 0001234"""
    assert extract_labels(text, "TRANSPORT_DOCUMENT") == {
        "waybill_no": "ABCD00000001", "discharge_port": "CAI MEP, VN", "delivery_place": "CAT LAI",
        "gross_weight": "2,129.500", "gross_weight_unit": "KGS",
        "net_weight": "2,025", "net_weight_unit": "KG",
        "packages": "3", "package_unit": "PALLETS", "volume": "12.5", "volume_unit": "CBM",
        "container_no": "XYZU0000202", "seal_no": "0001234",
    }


def test_conflicts_and_unlabelled_numbers_are_not_facts():
    text = """Invoice No. 001
    Invoice No. 002
    Gross Weight: 11 KG
    Gross Weight: 13 KG
    25 CTNS 300 KG
    Total Tax Amount: USD 12
    Invoice Amount: USD 1,034.50
    Incoterms: CIF HO CHI MINH"""
    assert extract_labels(text, "COMMERCIAL_INVOICE") == {
        "total_amount": "1,034.50", "currency": "USD", "invoice_terms": "CIF",
    }


def test_combined_route_and_vessel_labels_require_explicit_scope():
    text = "VESSEL / VOYAGE: CMA CGM LIBRA / 496N\nPOL: NORFOLK POD: CAI MEP"
    assert extract_labels(text, "ARRIVAL_NOTICE") == {
        "vessel": "CMA CGM LIBRA", "voyage": "496N", "loading_port": "NORFOLK", "discharge_port": "CAI MEP",
    }
    assert extract_labels("Total Invoice Value: 123.45 USD", "COMMERCIAL_INVOICE") == {
        "total_amount": "123.45", "currency": "USD",
    }


def test_vessel_table_and_arrival_are_separate_from_delivery_date():
    labels = extract_labels("""BILL OF LADING NO.:
    XYZW00012345
    VESSEL / VOYAGE  |  PORT OF LOADING DEPARTURE  |  PORT OF DISCHARGE  |  ETA
    BLUE RIVER 027N  |  TOKYO  |  May 02 2026  |  HAI PHONG  |  May 15 2026
    PLACE OF DELIVERY  |  ESTIMATED CARGO ARRIVAL DATE
    HA NOI  |  May 17 2026""", "DELIVERY_ORDER")
    assert labels == {"waybill_no": "XYZW00012345", "vessel": "BLUE RIVER",
                      "voyage": "027N", "arrival_date": "May 15 2026"}


def test_wrapped_voyage_and_eta():
    labels = extract_labels("""VESSEL/VOYAGE ARRIVING AT POD ETA AT POD: CAI MEP
    BLUE RIVER  |  CARGO PICKUP
    AB010Z  |  ON: Tuesday, 09 Jun, 2026 5:00 PM""", "ARRIVAL_NOTICE")
    assert labels == {"vessel": "BLUE RIVER", "voyage": "AB010Z", "arrival_date": "09 Jun, 2026"}


def test_shipping_totals_only_from_printed_rows():
    labels = extract_labels("Total: | 15 2222 KG\nBundles 11.008 CBM", "ARRIVAL_NOTICE")
    assert labels == {"packages": "15", "package_unit": "Bundles", "gross_weight": "2222",
                      "gross_weight_unit": "KG", "volume": "11.008", "volume_unit": "CBM"}
    assert extract_labels("TOTAL: | 15 Bundles | 2222 KG", "DELIVERY_ORDER") == {
        key: value for key, value in labels.items() if not key.startswith("volume")
    }
    assert extract_labels("TOTAL: | 15 2222 KG", "ARRIVAL_NOTICE") == {}
