"""Read-only MTS Business API requests. Paths, headers and body shapes are fixed here."""
import re

from fastapi import HTTPException

import mts_codes

ADMIN = {"location", "structure-sim", "personal-status", "personal", "sim-list"}
PHONE = r"7[0-9]{10}"
ACCOUNT = r"[0-9]{12}"
SIM = re.compile(r"(?i)(?:sim|icc)[_-]?(?:card)?[_-]?(?:no|num|number|id|serial)?")


def masked(value):
    def sensitive(key):
        return re.search("imsi|iccid", key, re.I) or SIM.fullmatch(key)

    if isinstance(value, list):
        return [masked(v) for v in value]
    if isinstance(value, dict):
        paired = sensitive(str(value.get("name", "")))
        result = {}
        for key, v in value.items():
            hide = paired and key == "value" or sensitive(key)
            if SIM.fullmatch(key) and isinstance(v, (dict, list)):
                hide = False
            result[key] = "скрыто" if hide else masked(v)
        return result
    return value


def error(message):
    raise HTTPException(422, {"code": "reference", "message": message})


def directory(action, query):
    query = query.strip().casefold()
    if action == "country":
        return {k: v for k, v in mts_codes.COUNTRY_CODES.items() if query in k.casefold() or query == v.casefold()}
    if action == "block-codes":
        return mts_codes.BLOCK_CODES
    if action == "http":
        return {k: v for k, v in mts_codes.HTTP_STATUS.items() if not query or str(k) == query}
    if action == "codes":
        return mts_codes.ERROR_CODES


def numbers(n, pattern, limit):
    items = list(dict.fromkeys(re.split(r"[,;\s]+", n)))
    if len(items) > limit or any(not re.fullmatch(pattern, item) for item in items):
        error(f"Проверьте список номеров, максимум {limit}")
    return items


def headers(action, q):
    if action != "personal-status":
        return {}
    result = {"x-soap-action": "http://schemas.sitels.ru/FORIS/IL/JsonApi/IGetOperationsResultService%GetOperationResult"}
    if q.number.strip():
        result["X-MTS-MSISDN"] = numbers(q.number.strip(), PHONE, 1)[0]
    return result


def method(action, q, period):
    n = q.number.strip()
    if action in ("operation", "requests", "request", "personal-status", "status"):
        if action != "requests" and not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", q.query):
            error("Проверьте EventID или messageId")
        if action == "operation":
            return "Operations/GetStatus", {}, {"eventId": q.query}
        if action == "personal-status":
            return "Operations/GetOperationResult", {}, {
                "request": {"Body": {"SourceTypeCode": "MTSBusinessAPI", "MessageId": q.query}},
                "SubscriberInformation": {"SubscriberName": "MobileAPI", "OperatorType": "MTSBusinessAPI"}}
        by_id = action == "status"
        chars = [] if by_id else [{"name": "MSISDN", "value": numbers(n, PHONE, 1)[0]}]
        body = {"relatedParty": [{"characteristic": chars}]}
        if action != "requests":
            body["relatedParty"].append({"id": q.query})
        if q.start or q.end or by_id:
            start = q.start or q.end
            end = q.end or start
            if by_id:
                period(q)
            elif start != end:
                error("Для заявок по номеру выберите одни сутки")
            body["validFor"] = {"startDateTime": f"{start}T00:00:00", "endDateTime": f"{end}T23:59:59"}
        return "Product/CheckRequestStatus" + ("ByUUID" if by_id else ""), {}, body
    if action in ("comments", "comments-account", "charges", "unpaid"):
        items = numbers(n, PHONE if action in ("charges", "comments") else ACCOUNT,
                        300 if action.startswith("comments") else 1000)
        if action == "charges":
            return "Bills/CheckCharges", ({"isBulk": "true"} if len(items) > 1 else {}), [{"id": i} for i in items]
        if action == "unpaid":
            return "Bills/GetUnpaidAmountByAccountNumber", {}, items
        if action == "comments":
            return "Service/GetCommentsByMSISDN", {}, {"msisdns": items}
        return "Service/GetCommentsByAccount", {}, {"accounts": items}
    if action == "structure":
        return "Service/HierarchyStructure", {}, None
    if action.startswith("structure-"):
        field = action[10:]
        pattern = {"inn": r"[0-9]{10}(?:[0-9]{2})?", "contract": r"[0-9A-Za-zА-Яа-я./_-]{1,50}",
                   "sim": r"[0-9]{18,22}", "msisdn": PHONE, "account": ACCOUNT}.get(field)
        if not pattern or not re.fullmatch(pattern, n):
            error("Проверьте номер для поиска по структуре")
        params = {field: n}
        if field in ("inn", "account", "contract"):
            params.update(pageNum=q.page, pageSize=q.page_size)
        return "Service/HierarchyStructure", params, None
    account = action.endswith("-account") or action in ("delivery", "promise")
    numbers(n, ACCOUNT if account else PHONE, 1)
    if action == "balance-account":
        return "Bills/CheckBalanceByAccount", {"accountNo": n, "fields": "MOAF"}, None
    if action in ("payments", "payments-account", "statement", "statement-account", "extended", "extended-account"):
        period(q)
        suffix = "ByAccount" if account else "ByMSISDN"
        if action.startswith("payments"):
            return "Bills/PaymentHistory" + suffix, {"accountNumber" if account else "msisdn": n,
                    "dateFrom": f"{q.start}T00:00:00Z", "dateTo": f"{q.end}T23:59:59Z"}, None
        name = "BillingStatementExtd" if action.startswith("extended") else "BillingStatement"
        return "Bills/" + name + suffix, {"account" if account else "msisdn": n,
                "startDateTime": f"{q.start}T00:00:00Z", "endDateTime": f"{q.end}T23:59:59Z"}, None
    if action in ("rules", "rules-account", "available-rules", "available-rules-account"):
        route = "Available" if action.startswith("available") else "Provided"
        body = {"personalAccountNumber" if account else "msisdn": n}
        if action != "available-rules-account":
            body["language"] = "Ru"
        return "CorporateBudget/" + route + "RulesBy" + ("Account" if account else "MSISDN"), {}, body
    if action == "delivery-phone":
        return "Bills/DocumentDeliveryMethodByMSISDN", {"customer.relatedParty.characteristic.name": "MSISDN",
                "customer.relatedParty.characteristic.value": n, "productRelationship.productLine.name": "BillDeliveries"}, None
    if action == "personal":
        return "PersonalData/PersonalDataInfo", {"contactMedium.phoneNumber": n}, None
    if action == "sim-list":
        return "Resources/GetAvailableSIM", {}, {"Msisdn": n, "SelectTopN": q.page_size}
    if action == "forwarding":
        return "Product/CallForwardingInfo", {"productCharacteristic.name": "MSISDN", "productCharacteristic.value": n,
                "productLine.name": "CallForwarding"}, None
    if action == "tariffs":
        return "Product/ProductInfo", {"marketSegment.characteristic.name": "MSISDN", "marketSegment.characteristic.value": n,
                "category.name": "AvailibleTariffPlann", "fields": "productOffering.externalId,productOffering.productOfferingPrice.price"}, None
    single = {"location": "Service/CurrentSubscriberLocation", "rental": "Bills/TariffRental", "sim-type": "Resources/SIMType"}
    if action in single:
        return single[action], {"msisdn": n}, None
    if action in ("services", "blocks", "prices", "available-services", "available-blocks"):
        params = {"category.name": "MobileConnectivity", "marketSegment.characteristic.name": "MSISDN",
                  "marketSegment.characteristic.value": n, "applyTimeZone": "true",
                  "productOffering.actionAllowed": "create" if action.startswith("available") else "none",
                  "productOffering.productSpecification.productSpecificationType.name":
                      "block" if action.endswith("blocks") else "service"}
        if action == "prices":
            params["fields"] = "CalculatePrices"
        return "Product/ProductInfo", params, None
    if action in ("delivery", "promise"):
        if action == "promise":
            return "Payment/PromisedPaymentParams", {"account": n}, None
        return "Bills/DocumentDeliveryMethodByAccount", {"accountNo": n, "productRelationship.productLine.name": "BillDeliveries",
                "customer.relatedParty.characteristic.name": "Activate", "customer.relatedParty.characteristic.value": "true"}, None
    if action == "balance":
        return "Bills/CheckBalanceByMSISDN", {"fields": "MOAF", "characteristic.name": "MSISDN",
                                               "characteristic.value": n}, None
    if action == "packages":
        return "Bills/ValidityInfo", {"fields": "MOAF,forisCounters,h2oProfile,ReturnServices",
                "customerAccount.accountNo": n, "customerAccount.productRelationship.product.productLine.name": "Counters"}, None
    if action == "plan":
        return "Product/BillPlanInfo", {"productCharacteristic.name": "MSISDN", "productCharacteristic.value": n,
                "productLine.name": "MobileConnectivity", "fields": "productCharacteristic,place.role,place.externalID,"
                "productOffering.name,productOffering.href,productOffering.externalID,productOffering.validFor,"
                "TariffProductWithRegionalTariff,RegionalTariffInfo"}, None
    error("Нет такого метода")
