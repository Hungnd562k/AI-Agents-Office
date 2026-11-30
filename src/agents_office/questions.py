"""Ngân hàng câu hỏi giả lập: các điểm nhập nhằng trong logic code, theo role.

Cùng `topic` giữa các role = cùng một điểm nhập nhằng. Khi giám đốc đã trả lời
một topic trên ticket, role khác gặp lại topic đó sẽ đọc quyết định thay vì hỏi lại.
"""

from __future__ import annotations

from agents_office.models import QuestionTemplate as Q

FEE_BOUNDARY = "fee_boundary"
NULL_STATUS = "null_status"
ROUNDING = "rounding"
SWALLOW = "swallow_error"
DATE_TZ = "date_tz"
LOCKED_SAVE = "locked_save"
PAGE_SIZE = "page_size"
DUP_CHECK = "dup_check"

QUESTION_BANK: dict[str, list[Q]] = {
    "analyst": [
        Q(FEE_BOUNDARY, "FeeService.cs:142",
          "if (term > 12)\n    rate = baseRate * 0.9m;",
          "Kỳ hạn đúng 12 tháng hiện không được giảm phí. Đây là bug hay chủ ý? "
          "Spec ghi \"từ 12 tháng\", code dùng \">\".",
          ("Chủ ý, giữ \">\" (12 tháng không giảm)", "Bug, phải là \">=\" theo spec"), 1),
        Q(DUP_CHECK, "ContractService.cs:310",
          "var exists = await _repo.ExistsAsync(code);\nif (exists) return;",
          "Trùng mã hợp đồng thì im lặng bỏ qua, không báo lỗi. Có chủ ý (idempotent) không?",
          ("Chủ ý, gọi lại nhiều lần vẫn an toàn", "Bug, phải trả lỗi trùng mã"), 0),
    ],
    "be": [
        Q(FEE_BOUNDARY, "FeeService.cs:142",
          "if (term > 12)\n    rate = baseRate * 0.9m;",
          "Kỳ hạn đúng 12 tháng có được giảm 10% không? Spec ghi \"từ 12 tháng\", code dùng \">\".",
          ("Giữ \">\" (12 tháng không giảm)", "Đổi \">=\" theo spec"), 1),
        Q(NULL_STATUS, "ContractRepo.cs:88",
          "WHERE c.status <> 'CLOSED'\n  AND c.branch_id = @branchId",
          "Hợp đồng có status NULL đang bị loại khỏi kết quả (so sánh <> với NULL). Có chủ ý không?",
          ("Đúng ý, bỏ qua hợp đồng NULL", "Coi NULL là đang mở: thêm OR status IS NULL"), 1),
        Q(ROUNDING, "InterestCalc.cs:57",
          "return Math.Round(amount, 0,\n    MidpointRounding.ToEven);",
          "Đang làm tròn kiểu ngân hàng (2.5 → 2). Cố ý, hay phải AwayFromZero (2.5 → 3) như màn hình cũ?",
          ("Giữ ToEven", "Đổi AwayFromZero"), 0),
        Q(SWALLOW, "ReportController.cs:203",
          "catch (Exception)\n{\n    return Ok(new List<ReportRow>());\n}",
          "Lỗi bị nuốt và API trả danh sách rỗng. Có phải để FE không hiện lỗi không?",
          ("Giữ nguyên", "Log lỗi và trả lỗi qua ApiResponseFactory"), 1),
    ],
    "fe": [
        Q(DATE_TZ, "ApprovalForm.razor:64",
          "<td>@item.ApproveDate.ToString(\"dd/MM/yyyy\")</td>",
          "Ngày lưu theo UTC nhưng hiển thị không đổi múi giờ, duyệt sau 17h sẽ lệch 1 ngày. Có chủ ý không?",
          ("Hiển thị đúng như lưu", "Đổi sang giờ Việt Nam (+7)"), 1),
        Q(LOCKED_SAVE, "ContractEdit.razor:121",
          "<button disabled=\"@(!IsDirty || IsLocked)\">\n    Lưu\n</button>",
          "Hồ sơ bị khóa thì disable cả nút Lưu, kể cả khi chỉ sửa ghi chú. Ghi chú có được sửa khi khóa không?",
          ("Khóa toàn bộ, giữ nguyên", "Cho lưu riêng phần ghi chú"), 0),
        Q(PAGE_SIZE, "SearchPage.razor:40",
          "private const int PageSize = 1000;",
          "Page size 1000 đặt cứng. Đây là cách làm tạm hay yêu cầu nghiệp vụ?",
          ("Giữ 1000", "Phân trang 50 dòng, cho chọn số dòng"), 1),
    ],
    "qc": [
        Q(FEE_BOUNDARY, "FeeServiceTests.cs:—",
          "[InlineData(12, ???)]",
          "Test biên: kỳ hạn đúng 12 tháng thì mong đợi có giảm 10% hay không?",
          ("Không giảm", "Có giảm 10%"), 1),
        Q(ROUNDING, "InterestCalcTests.cs:—",
          "Assert.Equal(???, Calc(2.5m));",
          "Mong đợi khi làm tròn 2.5 là 2 hay 3?",
          ("2 (ToEven)", "3 (AwayFromZero)"), 0),
        Q(NULL_STATUS, "contract_search.feature:—",
          "Given hợp đồng có status = NULL\nThen ???",
          "Hợp đồng status NULL có phải xuất hiện trong kết quả tra cứu không?",
          ("Không xuất hiện", "Có xuất hiện"), 1),
    ],
}
