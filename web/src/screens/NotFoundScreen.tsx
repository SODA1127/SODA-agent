import { Link } from 'react-router'
import { EmptyState, ScreenHeader } from '../components/ui'

export function NotFoundScreen() {
  return (
    <div>
      <ScreenHeader title="없는 페이지" />
      <div className="p-4">
        <EmptyState title="페이지를 찾을 수 없습니다">
          <Link to="/" className="text-accent underline underline-offset-2">
            프로젝트로 돌아가기
          </Link>
        </EmptyState>
      </div>
    </div>
  )
}
